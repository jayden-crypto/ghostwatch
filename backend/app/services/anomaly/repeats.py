"""Finds the step an execution keeps repeating without getting anywhere (rule repeated_step).

Two steps are the same when type, name, tool_name and input are the same. The count starts again at
every tool call the run has not made before: an agent that does something new in between is working,
not stuck. Other new steps do not reset it, because a stuck agent's model calls see a longer history,
and so a new input, every time.

What is found while the run goes on has to stay true. A step that is still running may yet turn out to have
been blocked, and then it doesn't count. So it is counted once it has ended, but it counts as new work at once.
"""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import NamedTuple

from sqlalchemy import Text, case, cast, func, or_, select
from sqlalchemy.orm import Session

from app.models import Step
from app.services.anomaly import thresholds
from app.services.anomaly.blocked import was_blocked
from app.services.evidence import json_excerpt


class StepCall(NamedTuple):
    """What it takes to compare a step with others: a digest instead of the input itself."""

    id: str
    ordinal: int
    type: str
    name: str
    tool_name: str | None
    input_digest: str | None  # None when the input is not known in full: not recorded, or truncated
    has_ended: bool
    left_out: bool  # blocked by a pause, or the tool is declared as one that may be called again and again


@dataclass(frozen=True)
class Repeat:
    name: str
    count: int
    first_id: str
    first_ordinal: int
    last_id: str
    last_ordinal: int
    input_excerpt: str | None = None
    looping: frozenset[str] = frozenset()  # every step that is repeated often enough for the rule


def longest_repeat(calls: Iterable[StepCall]) -> Repeat | None:
    """The most often repeated step, given an execution's steps in order.

    More steps can only make the count higher, never lower, so what is found in a run that is still
    going stays true.
    """
    known_tool_calls: set[tuple] = set()
    stretch: dict[tuple, tuple[StepCall, int]] = {}  # since the last new tool call: (first step, count)
    longest: Repeat | None = None
    looping: set[str] = set()
    for call in calls:
        if call.left_out:
            continue  # says nothing about the agent: neither a repeat nor new work
        key = (call.type, call.name, call.tool_name, call.input_digest)
        is_known = call.input_digest is not None
        if call.tool_name is not None and (not is_known or key not in known_tool_calls):
            stretch.clear()
            known_tool_calls.add(key)
        if not is_known or not call.has_ended:
            continue
        first, count = stretch.get(key, (call, 0))
        stretch[key] = (first, count + 1)
        if count + 1 >= thresholds.REPEATED_STEP_LIMIT:
            looping.add(call.name)
        if longest is None or count + 1 > longest.count:
            longest = Repeat(call.name, count + 1, first.id, first.ordinal, call.id, call.ordinal)
    return longest and replace(longest, looping=frozenset(looping))


def load_repeat(session: Session, execution_id: str) -> Repeat | None:
    """`longest_repeat` of a stored execution. Postgres digests the inputs, so only one is transferred."""
    digest = case(
        (Step.input.contains({"_truncated": True}), None),  # a shortened input proves nothing
        else_=func.md5(cast(Step.input, Text)),
    )
    rows = session.execute(
        select(
            Step.id,
            Step.ordinal,
            Step.type,
            Step.name,
            Step.tool_name,
            digest,
            Step.status != "running",
            or_(Step.metadata_.contains({"may_repeat": True}), was_blocked),
        )
        .where(Step.execution_id == execution_id)
        .order_by(Step.ordinal)
    )
    repeat = longest_repeat(StepCall(*row) for row in rows)
    if repeat is None:
        return None
    repeated_input = session.scalar(select(Step.input).where(Step.id == repeat.first_id))
    return replace(repeat, input_excerpt=json_excerpt(repeated_input))
