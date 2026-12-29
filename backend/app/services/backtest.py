"""What a limit on a tool would have done to the agent's stored runs (`@gw.tool(limits=[gw.max_value(...)])`)."""

import math
from decimal import Decimal
from typing import Any

from sqlalchemy import Numeric, case, cast, false, func, or_, select
from sqlalchemy.orm import Session

from app.models import Agent, Execution, Step
from app.schemas.agents import BacktestGroup, BacktestRun, LimitBacktest
from app.schemas.enums import TERMINAL_STATUSES
from app.services.anomaly.baseline import went_well

MAX_RUNS = 50  # listed one by one


def backtest_max_value(
    session: Session, agent: Agent, *, tool_name: str, field: str, limit: Decimal
) -> LimitBacktest:
    """Counts every call that the agent made, also those that failed.

    The SDK stops a value that is not a number as well, and so does this. But some calls can't be told from what is
    stored: an input above 64 KB is only stored as a preview, a Decimal is stored as text, and an argument may be
    stored under another name than the limit knows it by.

    A run that is only flagged by a limit (`tool_limit`) is a good one here. Otherwise a limit that is too low and has been
    observing for a while would look harmless, because it had flagged all the runs that speak against it.
    """
    value = Step.input[field]
    kind = func.jsonb_typeof(value)  # null if the input has no such field
    number = case((kind == "number", cast(value.astext, Numeric)))
    calls = (
        select(
            Step.execution_id,
            Execution.started_at,
            went_well(whatever=["tool_limit"]).label("good"),
            number.label("number"),
            or_(
                func.coalesce(number > limit, false()), kind.in_(["null", "boolean", "array", "object"])
            ).label("blocked"),
            or_(kind.is_(None), kind == "string").label("not_checked"),
        )
        .join(Execution, Execution.id == Step.execution_id)
        .where(
            Execution.agent_id == agent.id,
            Execution.replay_of.is_(None),
            Execution.status.in_(TERMINAL_STATUSES),
            Step.type == "tool_call",
            Step.tool_name == tool_name,
        )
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


def _as_float(value: Any) -> float | None:
    number = None if value is None else float(value)
    return number if number is not None and math.isfinite(number) else None
