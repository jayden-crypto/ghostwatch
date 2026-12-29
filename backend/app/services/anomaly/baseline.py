"""What an agent's recent history looks like: the baseline and the recent runs the rules compare against."""

import math
import statistics
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, ColumnElement, Exists, and_, cast, exists, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from app.models import Anomaly, Event, Execution, Intervention, RunControl, Step
from app.schemas.enums import TERMINAL_STATUSES
from app.services.anomaly import thresholds
from app.services.anomaly.blocked import was_blocked
from app.services.executions import tokens_total
from app.timeutil import milliseconds_between


def percentile_95(values: list[int]) -> int:
    """Nearest-rank 95th percentile: the smallest value with at least 95 % of the values at or below it."""
    ordered = sorted(values)
    return ordered[math.ceil(0.95 * len(ordered)) - 1]


@dataclass(frozen=True)
class Baseline:
    """The agent's last completed executions before the one being evaluated.

    Replays are left out, and so are runs a person stepped into: how long those took and what they
    did is not how the agent behaves on its own. Runs that were flagged are left out too (_normal_runs), or
    an agent that keeps misbehaving would soon count as normal.
    """

    durations_ms: list[int] = field(default_factory=list)  # without the wait of runs that people can join
    token_totals: list[int] = field(default_factory=list)  # only runs that reported tokens
    step_counts: list[int] = field(default_factory=list)
    # The tools of these runs, and of every run whose new tools were marked as expected.
    tool_names: frozenset[str] = frozenset()
    usual_steps: frozenset[str] = frozenset()  # completed in every one of these runs (_usual_steps)
    expected_duration_ms: int | None = None  # the longest of these runs whose duration_spike was expected
    expected_tokens: int | None = None  # the same for token_spike

    @property
    def runs(self) -> int:
        return len(self.durations_ms)

    @property
    def is_sufficient(self) -> bool:
        return self.runs >= thresholds.MIN_BASELINE_RUNS

    @property
    def has_token_baseline(self) -> bool:
        return len(self.token_totals) >= thresholds.MIN_BASELINE_RUNS

    @property
    def duration_median(self) -> float:
        return statistics.median(self.durations_ms)

    @property
    def duration_p95(self) -> int:
        return percentile_95(self.durations_ms)

    @property
    def token_median(self) -> float:
        return statistics.median(self.token_totals)

    @property
    def token_p95(self) -> int:
        return percentile_95(self.token_totals)

    @property
    def max_step_count(self) -> int:
        return max(self.step_counts)


@dataclass(frozen=True)
class UncountedTime:
    """The parts of a run's duration that are not the agent's own (contract §8).

    Both are 0 for a run that nobody can join.
    """

    paused_ms: int = 0
    wait_ms: int = 0  # before the first step, while people are still joining

    @property
    def total_ms(self) -> int:
        return self.paused_ms + self.wait_ms


NOTHING_UNCOUNTED = UncountedTime()


@dataclass(frozen=True)
class RecentRun:
    """One of the agent's recent terminal executions, newest first, including the one being evaluated."""

    execution_id: str
    status: str
    # Tools whose last call in the run failed. A retry that worked clears a tool; a blocked call is no call.
    failed_tools: frozenset[str]


def _history(execution: Execution):
    """Non-replay executions of the same agent that started no later than this one."""
    return select(Execution).where(
        Execution.agent_id == execution.agent_id,
        Execution.replay_of.is_(None),
        Execution.started_at <= execution.started_at,
    )


def _normal_runs(execution: Execution):
    """The agent's earlier runs that show how it behaves when all is well (Baseline)."""
    return _history(execution).where(
        went_well(),
        Execution.id != execution.id,
        ~_was_steered(Execution.id),
    )


def went_well(*, whatever: Collection[str] = ()) -> ColumnElement[bool]:
    """Whether a run completed and nothing of `medium` or above was found, except what somebody marked as expected.

    `whatever` are types of anomalies that don't count.
    """
    least = thresholds.SEVERITY_RANK[thresholds.KEEPS_OUT_OF_BASELINE]
    keeps_out = [severity for severity, rank in thresholds.SEVERITY_RANK.items() if rank >= least]
    return and_(
        Execution.status == "completed",
        ~exists().where(
            Anomaly.execution_id == Execution.id,
            Anomaly.severity.in_(keeps_out),
            Anomaly.status != "expected",
            Anomaly.type.not_in(whatever),
        ),
    )


def _was_steered(execution_id: Any) -> Exists:
    """Whether a person paused or instructed the run."""
    return exists().where(Intervention.execution_id == execution_id)


def _first_steps(session: Session, execution_ids: list[str]) -> dict[str, datetime]:
    """When the first step of each run started. Leaves out runs without a step and runs nobody can join."""
    rows = session.execute(
        select(Step.execution_id, func.min(Step.started_at))
        .join(RunControl, RunControl.execution_id == Step.execution_id)
        .where(Step.execution_id.in_(execution_ids))
        .group_by(Step.execution_id)
    )
    return {execution_id: started_at for execution_id, started_at in rows}


def load_uncounted_time(session: Session, execution: Execution) -> UncountedTime:
    control = session.get(RunControl, execution.id)
    if control is None:
        return NOTHING_UNCOUNTED
    first_step = _first_steps(session, [execution.id]).get(execution.id)
    if first_step is None:
        return UncountedTime(paused_ms=control.paused_ms)
    # A hold that ended before the first step is in `paused_ms` already.
    paused_ms = cast(Event.payload["paused_ms"].astext, BigInteger)
    held_ms = session.scalar(
        select(func.coalesce(func.sum(paused_ms), 0)).where(
            Event.execution_id == execution.id,
            Event.type.in_(["control.resumed", "control.pause_expired"]),
            Event.timestamp <= first_step,
        )
    )
    wait_ms = max(milliseconds_between(execution.started_at, first_step) - int(held_ms), 0)
    return UncountedTime(paused_ms=control.paused_ms, wait_ms=wait_ms)


def _usual_steps(session: Session, execution: Execution, runs: list[Execution]) -> frozenset[str]:
    """The names of the steps that completed in every one of `runs`.

    None if there are too few runs to call anything usual, or if this run can't be blamed for lacking one:
    it hasn't completed, or a person stepped in and may have told it to leave something out.
    """
    if execution.status != "completed" or len(runs) < thresholds.USUAL_STEP_MIN_RUNS:
        return frozenset()
    if session.scalar(select(_was_steered(execution.id))):
        return frozenset()
    names = session.scalars(
        select(Step.name)
        .where(Step.execution_id.in_([run.id for run in runs]), Step.status == "completed")
        .group_by(Step.name)
        .having(func.count(Step.execution_id.distinct()) == len(runs))
    )
    return frozenset(names)


def load_baseline(session: Session, execution: Execution) -> Baseline:
    runs = session.scalars(
        _normal_runs(execution)
        .order_by(Execution.started_at.desc(), Execution.id.desc())
        .limit(thresholds.BASELINE_SIZE)
    ).all()
    first_steps = _first_steps(session, [run.id for run in runs])  # nobody stepped in, so nothing was held

    def own_time(run: Execution) -> int:
        wait_ms = milliseconds_between(run.started_at, first_steps.get(run.id, run.started_at))
        return max(run.duration_ms - wait_ms, 0)

    expected: dict[str, set[str]] = {
        "duration_spike": set(),
        "token_spike": set(),
        "unexpected_pattern": set(),
    }
    for type_, execution_id in session.execute(
        select(Anomaly.type, Anomaly.execution_id).where(
            Anomaly.agent_id == execution.agent_id,
            Anomaly.status == "expected",
            Anomaly.type.in_(expected),
        )
    ):
        expected[type_].add(execution_id)

    tool_names = session.scalars(
        select(Step.tool_name)
        .where(
            Step.execution_id.in_({run.id for run in runs} | expected["unexpected_pattern"]),
            Step.tool_name.is_not(None),
        )
        .distinct()
    ).all()
    # The run's own values, not the anomaly's: one that was raised while the run went on may have kept its numbers.
    durations = [
        own_time(run) for run in runs if run.id in expected["duration_spike"] and run.duration_ms is not None
    ]
    tokens = [tokens_total(run) or 0 for run in runs if run.id in expected["token_spike"]]
    return Baseline(
        durations_ms=[own_time(run) for run in runs if run.duration_ms is not None],
        token_totals=[total for run in runs if (total := tokens_total(run)) is not None],
        step_counts=[run.step_count for run in runs],
        tool_names=frozenset(tool_names),
        usual_steps=_usual_steps(session, execution, runs),
        expected_duration_ms=max(durations, default=None),
        expected_tokens=max(tokens, default=None),
    )


def load_older_tools(session: Session, execution: Execution, tool_names: set[str]) -> frozenset[str]:
    """Which of these tools a normal run of the agent has used at any time, not just one of the last 20.

    Some tools are rarely needed. That a run needs one again is no reason for an alarm.
    """
    if not tool_names:
        return frozenset()
    return frozenset(
        session.scalars(
            select(Step.tool_name)
            .where(
                Step.tool_name.in_(tool_names),
                Step.execution_id.in_(_normal_runs(execution).with_only_columns(Execution.id)),
            )
            .distinct()
        )
    )


def load_recent_runs(session: Session, execution: Execution) -> list[RecentRun]:
    """The agent's last terminal, non-replay executions up to and including this one, newest first.

    The execution being evaluated is always first, even if it is a replay, so agent-level rules can
    tell whether it is part of the pattern.
    """
    others = session.scalars(
        _history(execution)
        .where(Execution.status.in_(TERMINAL_STATUSES), Execution.id != execution.id)
        .order_by(Execution.started_at.desc(), Execution.id.desc())
        .limit(thresholds.TIMEOUTS_WINDOW - 1)
    ).all()
    runs = [execution, *others]
    failed: dict[str, set[str]] = {run.id: set() for run in runs}
    last_calls = (
        select(Step.execution_id, Step.tool_name, Step.status)
        .where(Step.execution_id.in_(list(failed)), Step.tool_name.is_not(None), ~was_blocked)
        .ext(distinct_on(Step.execution_id, Step.tool_name))
        .order_by(Step.execution_id, Step.tool_name, Step.ordinal.desc())
    )
    for execution_id, tool_name, status in session.execute(last_calls):
        if status == "failed":
            failed[execution_id].add(tool_name)
    return [RecentRun(run.id, run.status, frozenset(failed[run.id])) for run in runs]
