"""Finds the step an execution keeps repeating without getting anywhere (rule repeated_step).

Two steps are the same when type, name, tool_name and input are the same. The count starts again at
every tool call the run has not made before: an agent that does something new in between is working,
not stuck. Other new steps do not reset it, because a stuck agent's model calls see a longer history,
and so a new input, every time.

What is found while the run goes on has to stay true. A step that is still running may yet turn out to have
been blocked, and then it doesn't count. So it is counted once it has ended, but it counts as new work at once.
"""

from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, replace
from typing import NamedTuple

from sqlalchemy import Text, and_, case, cast, func, or_, select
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
    # The last call of the tool answered something that none of them had before (`_load` only).
    last_answer_is_new: bool = False
    looping: frozenset[str] = (
        frozenset()
    )  # every step repeated often enough for the rule (`longest_repeat` only)


@dataclass
class _Stretch:
    """The same step again and again since the last new tool call."""

    first: StepCall
    last: StepCall
    count: int = 0
    latest_ordinal: int = 0  # `last`, or a later one that is still running and so not counted
    widest_gap: int = 1  # from one of them to the next, in steps


def longest_repeat(calls: Iterable[StepCall]) -> Repeat | None:
    """The most often repeated step, given an execution's steps in order.

    More steps can only make the count higher, never lower, so what is found in a run that is still
    going stays true.
    """
    return _repeats(calls)[0]


def repeat_at_end(calls: Iterable[StepCall]) -> Repeat | None:
    """The most often repeated step among those that the run was still repeating when it ended.

    It was, if the next round was not overdue: fewer steps have followed the last one than there ever were
    from one to the next. An agent that got out of its loop and failed later was not stuck in it.
    """
    return _repeats(calls)[1]


def _repeats(calls: Iterable[StepCall]) -> tuple[Repeat | None, Repeat | None]:
    """(`longest_repeat`, `repeat_at_end`)"""
    known_tool_calls: set[tuple] = set()
    stretches: dict[tuple, _Stretch] = {}  # since the last new tool call
    longest: Repeat | None = None
    looping: set[str] = set()
    last_ordinal = 0
    for call in calls:
        if call.left_out:
            continue  # says nothing about the agent: neither a repeat nor new work
        last_ordinal = call.ordinal
        key = (call.type, call.name, call.tool_name, call.input_digest)
        is_known = call.input_digest is not None
        if call.tool_name is not None and (not is_known or key not in known_tool_calls):
            stretches.clear()
            known_tool_calls.add(key)
        if not is_known:
            continue
        stretch = stretches.get(key)
        if stretch is not None:
            stretch.widest_gap = max(stretch.widest_gap, call.ordinal - stretch.latest_ordinal)
            stretch.latest_ordinal = call.ordinal
        if not call.has_ended:
            continue
        if stretch is None:
            stretch = stretches[key] = _Stretch(call, call, latest_ordinal=call.ordinal)
        stretch.last = call
        stretch.count += 1
        if stretch.count >= thresholds.REPEATED_STEP_LIMIT:
            looping.add(call.name)
        if longest is None or stretch.count > longest.count:
            longest = _as_repeat(stretch)
    going_on = [s for s in stretches.values() if last_ordinal - s.latest_ordinal < s.widest_gap]
    at_end = max(going_on, key=lambda stretch: stretch.count, default=None)
    return (
        longest and replace(longest, looping=frozenset(looping)),
        _as_repeat(at_end) if at_end is not None else None,
    )


def _as_repeat(stretch: _Stretch) -> Repeat:
    first, last = stretch.first, stretch.last
    return Repeat(last.name, stretch.count, first.id, first.ordinal, last.id, last.ordinal)


def load_repeat(
    session: Session,
    execution_id: str,
    *,
    started_late: Collection[str] = (),
    ended_late: Collection[str] = (),
) -> Repeat | None:
    """`longest_repeat` of a stored execution. The ids are of steps that started or ended after its timeout."""
    return _load(session, execution_id, longest_repeat, started_late, ended_late)


def load_repeat_at_end(
    session: Session,
    execution_id: str,
    *,
    started_late: Collection[str] = (),
    ended_late: Collection[str] = (),
) -> Repeat | None:
    """`repeat_at_end` of a stored execution. The ids are as for `load_repeat`."""
    return _load(session, execution_id, repeat_at_end, started_late, ended_late)


def _load(
    session: Session,
    execution_id: str,
    find: Callable[[Iterable[StepCall]], Repeat | None],
    started_late: Collection[str] = (),
    ended_late: Collection[str] = (),
) -> Repeat | None:
    """Postgres digests the inputs, so only one is transferred."""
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
            and_(Step.status != "running", Step.id.not_in(ended_late)),
            or_(Step.metadata_.contains({"may_repeat": True}), was_blocked),
        )
        .where(Step.execution_id == execution_id, Step.id.not_in(started_late))
        .order_by(Step.ordinal)
    )
    repeat = find(StepCall(*row) for row in rows)
    if repeat is None:
        return None
    first = session.get_one(Step, repeat.first_id)
    if first.tool_name is not None and repeat.count >= thresholds.REPEATED_STEP_LIMIT:
        # Not for model calls: they word the same answer differently every time.
        outputs = session.scalars(
            select(func.md5(cast(Step.output, Text)))
            .where(
                Step.execution_id == execution_id,
                Step.ordinal.between(repeat.first_ordinal, repeat.last_ordinal),
                Step.status == "completed",
                Step.type == first.type,
                Step.name == first.name,
                Step.tool_name == first.tool_name,
                Step.input == first.input,
            )
            .order_by(Step.ordinal)
        ).all()
        last_completed = session.get_one(Step, repeat.last_id).status == "completed"
        is_new = last_completed and None not in outputs and outputs[-1] not in outputs[:-1]
        repeat = replace(repeat, last_answer_is_new=is_new)
    return replace(repeat, input_excerpt=json_excerpt(first.input))
