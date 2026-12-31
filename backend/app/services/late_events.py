"""What an agent sends after the sweeper has timed its run out.

A run that sends nothing for too long is ended by the sweeper, but its agent may only have been slow, or cut
off from Ghostwatch. What it sends later is stored, and the run stays as it ended.

The sweeper's `execution.timed_out` event takes the next free seq, and the agent's SDK, which doesn't know
of it, uses the same number for its own next event. So everything the agent numbers from there on is stored
one higher. That way the log stays in order, and whoever has read up to the timeout finds the rest after it.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import Row, func, inspect, select
from sqlalchemy.orm import Session

from app.models import Event, Execution, Step

# The payload of the sweeper's own event. An agent can't send it: the API takes no payload for a timeout.
# Timeouts stored before this mark existed have none, and their runs take only log events.
ENDED_BY_GHOSTWATCH = {"ended_by": "ghostwatch"}
AGENTS_OWN_END = ("execution.completed", "execution.failed", "execution.timed_out")
STEP_ENDS = ("step.completed", "step.failed")


def sweeper_timeout_seq(session: Session, execution: Execution) -> int | None:
    """The seq of the timeout with which the sweeper ended this run, or None if it didn't."""
    if execution.status != "timed_out":
        return None
    return session.scalar(
        select(Event.seq).where(
            Event.execution_id == execution.id,
            Event.type == "execution.timed_out",
            Event.payload.contains(ENDED_BY_GHOSTWATCH),
        )
    )


def stored_seq(seq: int, timeout_seq: int | None) -> int:
    """The number under which an event with the agent's `seq` is stored."""
    return seq if timeout_seq is None or seq < timeout_seq else seq + 1


def agent_has_ended(session: Session, execution_id: str, timeout_seq: int) -> bool:
    """Whether the agent has reported its own end since the timeout."""
    end = select(Event.id).where(
        Event.execution_id == execution_id, Event.seq > timeout_seq, Event.type.in_(AGENTS_OWN_END)
    )
    return session.scalar(end.limit(1)) is not None


def count_missing_events(session: Session, execution_id: str) -> int:
    """How many events before the run's last one never arrived. An agent numbers them 1, 2, 3 and so on."""
    last, stored = session.execute(
        select(func.max(Event.seq), func.count()).where(Event.execution_id == execution_id)
    ).one()
    return (last or 0) - stored


@dataclass(frozen=True)
class LateReport:
    events: Sequence[Row]  # (id, type, step_id) of what came after the timeout, in order
    started: frozenset[str]  # steps that Ghostwatch first heard of after the timeout
    ended: dict[str, Step]  # steps that were open at the timeout and have ended since, as they are now

    def steps_at_timeout(self, steps: Sequence[Step]) -> list[Step]:
        """The run's steps as Ghostwatch knew them when it timed the run out."""
        return [
            _still_open(step) if step.id in self.ended else step
            for step in steps
            if step.id not in self.started
        ]

    @property
    def end(self) -> Row | None:
        return next((event for event in self.events if event.type in AGENTS_OWN_END), None)


def load_late_report(session: Session, execution: Execution, steps: Sequence[Step]) -> LateReport | None:
    timeout_seq = sweeper_timeout_seq(session, execution)
    if timeout_seq is None:
        return None
    events = session.execute(
        select(Event.id, Event.type, Event.payload["step_id"].astext.label("step_id"))
        .where(Event.execution_id == execution.id, Event.seq > timeout_seq)
        .order_by(Event.seq)
    ).all()
    if not events:
        return None
    started = frozenset(event.step_id for event in events if event.type == "step.started")
    ended = {event.step_id for event in events if event.type in STEP_ENDS} - started
    return LateReport(events, started, {step.id: step for step in steps if step.id in ended})


def _still_open(step: Step) -> Step:
    """A copy, which is never stored, of a step without what its end brought."""
    values = {column.key: getattr(step, column.key) for column in inspect(Step).column_attrs}
    of_the_end = ("ended_at", "duration_ms", "output", "error", "tokens_input", "tokens_output")
    return Step(**{**values, **dict.fromkeys(of_the_end), "status": "running"})
