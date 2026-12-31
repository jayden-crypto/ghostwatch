"""Runs the rules and stores what they raise: all of them when an execution ends, some while it runs."""

import logging
from collections.abc import Iterable, Sequence
from dataclasses import replace

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, defer, load_only

from app import ids
from app.models import Agent, Anomaly, Event, Execution, RunControl, Step
from app.services import late_events
from app.services.anomaly import thresholds
from app.services.anomaly.baseline import (
    Baseline,
    load_baseline,
    load_older_tools,
    load_recent_runs,
    load_uncounted_time,
)
from app.services.anomaly.repeats import load_repeat
from app.services.anomaly.rules import (
    ABOUT_THE_RUN,
    BASELINE_RULES,
    LIVE_RULES,
    RULES,
    AnomalyDraft,
    RuleInput,
    SoFar,
    StaleInfo,
)
from app.timeutil import milliseconds_between, utcnow

logger = logging.getLogger("ghostwatch")

STILL_RUNNING = " The execution was still running when this was raised."


def evaluate(session: Session, execution: Execution, *, stale: StaleInfo | None = None) -> list[Anomaly]:
    """Evaluate every rule for an execution that has ended. Returns the anomalies that are new.

    An anomaly that was raised while the execution was running is brought up to date (`_store`). Running this
    again for the same execution creates nothing.
    """
    rule_input = _load_rule_input(session, execution, stale)
    baseline = rule_input.baseline
    if not baseline.is_sufficient:
        logger.info(
            "Anomaly rules %s skipped for %s: %d baseline run(s), %d needed",
            sorted(BASELINE_RULES),
            execution.id,
            baseline.runs,
            thresholds.MIN_BASELINE_RUNS,
        )
    return _store(session, execution, (rule(rule_input) for rule in RULES))


def _load_rule_input(session: Session, execution: Execution, stale: StaleInfo | None = None) -> RuleInput:
    """Everything the rules need for an execution that has ended. The history is the one before that execution.

    What an agent sent after the sweeper's timeout is left out: the anomalies don't know of it.
    """
    steps = session.scalars(
        select(Step)
        .where(Step.execution_id == execution.id)
        .order_by(Step.ordinal)
        .options(defer(Step.input), defer(Step.output))  # they can be large, and no rule looks at them
    ).all()
    late = late_events.load_late_report(session, execution, steps)
    if late is not None:
        steps = late.steps_at_timeout(steps)
    baseline = load_baseline(session, execution)
    return RuleInput(
        execution=execution,
        steps=steps,
        baseline=baseline,
        recent_runs=load_recent_runs(session, execution),
        agent_slug=session.scalar(select(Agent.slug).where(Agent.id == execution.agent_id)),
        stale=stale,
        uncounted=load_uncounted_time(session, execution),
        repeat=load_repeat(
            session,
            execution.id,
            started_late=late.started if late else (),
            ended_late=late.ended if late else (),
        ),
        older_tools=_load_older_tools(session, execution, steps, baseline),
        missing_events=late_events.count_missing_events(session, execution.id),
    )


def has_new_problem(session: Session, execution: Execution, earlier: Execution) -> bool:
    """Whether an execution has a problem of high severity or above that an earlier one of the agent didn't have.

    Both have ended. The same type is not enough for the same problem: it has to be about the same tools, steps
    or limits, too. The names come from the rules, which look at both executions again, because an anomaly
    doesn't store all of them. If the rules don't find it any more, nobody can tell, and it counts as new.

    A problem that was `resolved` in the earlier execution is new if it is back. One that is `expected` there is
    not, except a spike: it is only raised again if it goes beyond what was accepted.
    """
    new, old = _severe_statuses(session, execution), _severe_statuses(session, earlier)
    known = {
        type_
        for type_, status in old.items()
        if status in ("open", "acknowledged") or (status == "expected" and type_ not in ABOUT_THE_RUN)
    }
    if not new.keys() <= known:
        return True
    named = new.keys() - ABOUT_THE_RUN
    if not named:
        return False
    about, about_earlier = _severe_subjects(session, execution), _severe_subjects(session, earlier)
    return any(
        type_ not in about or type_ not in about_earlier or not about[type_] <= about_earlier[type_]
        for type_ in named
    )


def _is_severe(severity: str) -> bool:
    return thresholds.SEVERITY_RANK[severity] >= thresholds.SEVERITY_RANK["high"]


def _severe_statuses(session: Session, execution: Execution) -> dict[str, str]:
    """The status of each of the execution's anomalies of high severity or above, by type."""
    rows = session.execute(
        select(Anomaly.type, Anomaly.severity, Anomaly.status).where(Anomaly.execution_id == execution.id)
    )
    return {type_: status for type_, severity, status in rows if _is_severe(severity)}


def _severe_subjects(session: Session, execution: Execution) -> dict[str, frozenset[str]]:
    """What the rules find in the execution now, if it is of high severity or above: what each is about, by type."""
    rule_input = _load_rule_input(session, execution)
    drafts = (rule(rule_input) for rule in RULES)
    return {draft.type: draft.about for draft in drafts if draft is not None and _is_severe(draft.severity)}


def _load_older_tools(
    session: Session, execution: Execution, steps: Sequence[Step], baseline: Baseline
) -> frozenset[str]:
    if not baseline.is_sufficient:
        return frozenset()
    used = {step.tool_name for step in steps if step.tool_name}
    return load_older_tools(session, execution, used - baseline.tool_names)


def evaluate_running(session: Session, execution_id: str) -> list[Anomaly]:
    """Check an execution that is still running. Returns the anomalies that are new; commits them.

    The check itself only reads and takes no lock, so ingestion never waits for it. The execution row
    is locked just to store a finding: first, as ingestion does. Inserting without that lock would wait
    for a batch in progress while that batch may be waiting for this insert.
    """
    drafts = _live_drafts(session, execution_id)
    if not drafts:
        return []
    with session.begin_nested():
        execution = session.scalars(
            select(Execution)
            .where(Execution.id == execution_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).one()
        # If it ended in the meantime, every rule has already been evaluated for it.
        created = _store(session, execution, drafts) if execution.status == "running" else []
    session.commit()
    return created


def _live_drafts(session: Session, execution_id: str) -> list[AnomalyDraft]:
    """What the live rules find that has not been raised on this execution yet, or only with a lower severity."""
    rank = thresholds.SEVERITY_RANK
    raised = {
        type_: rank[severity]
        for type_, severity in session.execute(
            select(Anomaly.type, Anomaly.severity).where(Anomaly.execution_id == execution_id)
        )
    }
    # No live rule goes above high, so what is high already can wait for the end.
    rules = {type_: rule for type_, rule in LIVE_RULES.items() if raised.get(type_, -1) < rank["high"]}
    if not rules:
        return []
    execution = session.get(Execution, execution_id, populate_existing=True)
    baseline = load_baseline(session, execution) if rules.keys() & BASELINE_RULES else Baseline()
    # The rules only look at failed and retried steps and at new tools, and at nothing large in them. A retry
    # that is still running may yet turn out to have been blocked, so it waits for a later sweep.
    wanted = [Step.status == "failed", and_(Step.attempt > 1, Step.status != "running")]
    if "unexpected_pattern" in rules and baseline.is_sufficient:
        new_tool = and_(Step.tool_name.is_not(None), Step.tool_name.not_in(baseline.tool_names))
        wanted.append(and_(new_tool, Step.attempt == 1))
    steps = session.scalars(
        select(Step)
        .where(Step.execution_id == execution_id, or_(*wanted))
        .order_by(Step.ordinal)
        .options(
            load_only(
                Step.ordinal,
                Step.name,
                Step.type,
                Step.status,
                Step.tool_name,
                Step.attempt,
                Step.error,
                Step.metadata_,
            )
        )
    ).all()
    rule_input = RuleInput(
        execution=execution,
        steps=steps,
        baseline=baseline,
        agent_slug=session.scalar(select(Agent.slug).where(Agent.id == execution.agent_id)),
        repeat=load_repeat(session, execution_id) if "repeated_step" in rules else None,
        older_tools=_load_older_tools(session, execution, steps, baseline),
        so_far=_load_so_far(session, execution),
    )
    drafts = [
        draft
        for rule in rules.values()
        if (draft := rule(rule_input)) is not None and rank[draft.severity] > raised.get(draft.type, -1)
    ]
    return [replace(draft, explanation=draft.explanation + STILL_RUNNING) for draft in drafts]


def _load_so_far(session: Session, execution: Execution) -> SoFar:
    """The time comes from the newest event, not from our own clock: like `duration_ms`, it is then the agent's
    clock at both ends, and the run cannot turn out to be shorter. Events may also arrive late, after an outage
    for example, and then our clock would make a quick run look slow.
    """
    tokens_input, tokens_output = session.execute(
        select(func.sum(Step.tokens_input), func.sum(Step.tokens_output)).where(
            Step.execution_id == execution.id
        )
    ).one()
    is_unknown = tokens_input is None and tokens_output is None
    duration_ms = None
    if session.get(RunControl, execution.id) is None:
        newest = session.scalar(
            select(Event.timestamp)
            .where(Event.execution_id == execution.id)
            .order_by(Event.seq.desc())
            .limit(1)
        )
        duration_ms = milliseconds_between(execution.started_at, newest) if newest else None
    return SoFar(
        tokens=None if is_unknown else (tokens_input or 0) + (tokens_output or 0),
        duration_ms=duration_ms,
    )


def _store(session: Session, execution: Execution, drafts: Iterable[AnomalyDraft | None]) -> list[Anomaly]:
    """One anomaly per execution and type. Returns the new ones.

    A finding that already has an anomaly updates it, and leaves its id and `detected_at` as they are. But it
    never makes it weaker: if the baseline has changed since, the anomaly keeps what it was raised with. The
    exception is a repeated step, because only its last answer tells a wait from a loop. If a finding gets more
    severe, it is open again: whoever has seen it, has not seen this.
    """
    rank = thresholds.SEVERITY_RANK
    existing = {
        anomaly.type: anomaly
        for anomaly in session.scalars(select(Anomaly).where(Anomaly.execution_id == execution.id))
    }
    created: list[Anomaly] = []
    for draft in drafts:
        if draft is None:
            continue
        found = {
            "severity": draft.severity,
            "rule_id": draft.rule_id,
            "title": draft.title,
            "explanation": draft.explanation,
            "evidence": draft.evidence,
        }
        if (earlier := existing.get(draft.type)) is not None:
            if rank[draft.severity] > rank[earlier.severity]:
                earlier.status = "open"
            if rank[draft.severity] >= rank[earlier.severity] or draft.type == "repeated_step":
                for name, value in found.items():
                    setattr(earlier, name, value)
            continue
        anomaly_id = session.scalar(
            insert(Anomaly)
            .values(
                id=ids.new_id(ids.ANOMALY),
                agent_id=execution.agent_id,
                execution_id=execution.id,
                type=draft.type,
                status="open",
                detected_at=utcnow(),
                **found,
            )
            .on_conflict_do_nothing(index_elements=[Anomaly.execution_id, Anomaly.type])
            .returning(Anomaly.id)
        )
        if anomaly_id is not None:
            created.append(session.get(Anomaly, anomaly_id))
    return created
