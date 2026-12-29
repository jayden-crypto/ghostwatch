"""What a limit on a tool would have done to the agent's stored runs (`@gw.tool(limits=[gw.max_value(...)])`)."""

import json
import math
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, Numeric, and_, case, cast, false, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB, aggregate_order_by
from sqlalchemy.orm import Session

from app.models import Agent, Execution, Step
from app.schemas.agents import (
    BacktestGroup,
    BacktestRun,
    LimitBacktest,
    LimitSuggestion,
    LimitSuggestions,
)
from app.schemas.enums import TERMINAL_STATUSES
from app.services.anomaly.baseline import went_well
from app.services.anomaly.thresholds import MIN_BASELINE_RUNS

MAX_RUNS = 50  # listed one by one
MAX_ARGUMENTS = 20  # of one run that are compared with the good runs


def _finished_calls(agent_id: str) -> list[ColumnElement[bool]]:
    return [
        Execution.agent_id == agent_id,
        Execution.replay_of.is_(None),
        Execution.status.in_(TERMINAL_STATUSES),
        Step.type == "tool_call",
    ]


def _good() -> ColumnElement[bool]:
    """Whether a run is a good one here, which one that is only flagged by a limit (`tool_limit`) is as well.

    Otherwise a limit that is too low and has been observing for a while would look harmless, because it had flagged all
    the runs that speak against it.
    """
    return went_well(whatever=["tool_limit"])


def backtest_max_value(
    session: Session, agent: Agent, *, tool_name: str, field: str, limit: Decimal
) -> LimitBacktest:
    """Counts every call that the agent made, also those that failed.

    The SDK stops a value that is not a number as well, and so does this. But some calls can't be told from what is
    stored: an input above 64 KB is only stored as a preview, a Decimal is stored as text, and an argument may be
    stored under another name than the limit knows it by.
    """
    value = Step.input[field]
    kind = func.jsonb_typeof(value)  # null if the input has no such field
    number = case((kind == "number", cast(value.astext, Numeric)))
    calls = (
        select(
            Step.execution_id,
            Execution.started_at,
            _good().label("good"),
            number.label("number"),
            or_(
                func.coalesce(number > limit, false()), kind.in_(["null", "boolean", "array", "object"])
            ).label("blocked"),
            or_(kind.is_(None), kind == "string").label("not_checked"),
        )
        .join(Execution, Execution.id == Step.execution_id)
        .where(*_finished_calls(agent.id), Step.tool_name == tool_name)
        .subquery()
    )
    runs = (
        select(
            calls.c.execution_id,
            calls.c.started_at,
            calls.c.good,
            func.count().label("calls"),
            func.count().filter(calls.c.blocked).label("blocked"),
            func.count().filter(calls.c.not_checked).label("not_checked"),
            func.max(calls.c.number).label("highest"),
        )
        .group_by(calls.c.execution_id, calls.c.started_at, calls.c.good)
        .cte()
    )
    groups = {
        row.good: BacktestGroup(
            runs=row.runs,
            calls=row.calls,
            blocked=row.blocked,
            not_checked=row.not_checked,
            runs_blocked=row.runs_blocked,
            highest=_as_float(row.highest),
        )
        for row in session.execute(
            select(
                runs.c.good,
                func.count().label("runs"),
                func.sum(runs.c.calls).label("calls"),
                func.sum(runs.c.blocked).label("blocked"),
                func.sum(runs.c.not_checked).label("not_checked"),
                func.count().filter(runs.c.blocked > 0).label("runs_blocked"),
                func.max(runs.c.highest).label("highest"),
            ).group_by(runs.c.good)
        )
    }
    # The good runs first: those are the ones that the limit should have left alone.
    listed = session.execute(
        select(runs)
        .where(runs.c.blocked > 0)
        .order_by(runs.c.good.desc(), runs.c.started_at.desc(), runs.c.execution_id)
        .limit(MAX_RUNS)
    )
    none = BacktestGroup(runs=0, calls=0, blocked=0, not_checked=0, runs_blocked=0, highest=None)
    return LimitBacktest(
        tool_name=tool_name,
        field=field,
        max_value=float(limit),
        good=groups.get(True, none),
        other=groups.get(False, none),
        runs=[
            BacktestRun(
                execution_id=row.execution_id,
                started_at=row.started_at,
                good=row.good,
                blocked=row.blocked,
                highest=_as_float(row.highest),
            )
            for row in listed
        ],
    )


def suggest_limits(session: Session, execution: Execution) -> LimitSuggestions:
    """Limits that would have stopped a call of this run and none of the agent's earlier good runs.

    A number that is higher than in all of those is suggested with the highest good value as the limit. Whether that
    is why the run went wrong, nobody knows from this: an invoice number that goes up all the time looks the same.
    """
    entry = func.jsonb_each(case((func.jsonb_typeof(Step.input) == "object", Step.input))).table_valued(
        "key", "value", joins_implicitly=True
    )
    value = cast(entry.c.value, JSONB)
    number = case((func.jsonb_typeof(value) == "number", cast(value[()].astext, Numeric)))
    numbers = session.execute(
        select(
            Step.tool_name,
            entry.c.key.label("field"),
            func.max(number).label("highest"),
            func.array_agg(aggregate_order_by(Step.id, number.desc(), Step.ordinal))[1].label("step_id"),
        )
        .where(
            Step.execution_id == execution.id,
            Step.type == "tool_call",
            Step.tool_name.is_not(None),
            ~Step.input.contains({"_truncated": True}),
            func.jsonb_typeof(value) == "number",
        )
        .group_by(Step.tool_name, entry.c.key)
        .order_by(Step.tool_name, entry.c.key)
        .limit(MAX_ARGUMENTS)
    ).all()

    if not numbers:
        return LimitSuggestions(suggestions=[], reason="no_numbers")

    # Only earlier runs. One that did something bad unnoticed counts as good, and would hide its own number.
    columns: list[ColumnElement[Any]] = []
    for tool_name, field, _, _ in numbers:
        given = Step.input[field]
        good_number = case(
            (
                and_(Step.tool_name == tool_name, func.jsonb_typeof(given) == "number"),
                cast(given.astext, Numeric),
            )
        )
        columns += [
            func.max(good_number),
            func.count(case((good_number.is_not(None), Step.execution_id)).distinct()),
        ]
    earlier = session.execute(
        select(*columns)
        .join(Execution, Execution.id == Step.execution_id)
        .where(
            *_finished_calls(execution.agent_id),
            Step.tool_name.in_({row.tool_name for row in numbers}),
            Execution.started_at < execution.started_at,
            _good(),
        )
    ).one()

    agent = session.get_one(Agent, execution.agent_id)
    suggestions = []
    compared = 0
    for (tool_name, field, highest, step_id), limit, runs in zip(
        numbers, earlier[::2], earlier[1::2], strict=True
    ):
        if runs < MIN_BASELINE_RUNS or _as_float(limit) is None:
            continue
        compared += 1
        if highest <= limit:
            continue
        # As it is stored: a float would round a large whole number, and the limit might stop the run it is from.
        shown = int(limit) if limit == int(limit) else limit
        suggestions.append(
            LimitSuggestion(
                step_id=step_id,
                observed=_as_float(highest),
                code=f"gw.max_value({json.dumps(field, ensure_ascii=False)}, {shown})",
                backtest=backtest_max_value(session, agent, tool_name=tool_name, field=field, limit=limit),
            )
        )
    reason = None
    if not suggestions:
        reason = "nothing_unusual" if compared else "too_few_good_runs"
    return LimitSuggestions(suggestions=suggestions, reason=reason)


def _as_float(value: Any) -> float | None:
    number = None if value is None else float(value)
    return number if number is not None and math.isfinite(number) else None
