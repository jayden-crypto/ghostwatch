"""Event ingestion: the only way execution state changes (contract §5).

`events` is the append-only evidentiary record. Steps, status and totals are derived from the new
events of a batch inside the same transaction that stores them, so they can never disagree.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app import ids
from app.errors import ApiError, not_found
from app.models import Anomaly, Event, Execution, Investigation, RunControl, Step
from app.schemas import events as schemas
from app.services import control as control_service
from app.services import late_events, live, outcomes, pricing
from app.services import replay as replay_service
from app.services.anomaly import engine as anomaly_engine
from app.services.anomaly.rules import StaleInfo
from app.services.anomaly.thresholds import DEFAULT_TIMEOUT_MS, SEVERITY_RANK
from app.services.investigation import engine as investigation_engine
from app.services.payloads import cap_error, cap_text, truncate_json
from app.timeutil import format_timestamp, milliseconds_between, utcnow

TERMINAL_EVENT_STATUS = {
    "execution.completed": "completed",
    "execution.failed": "failed",
    "execution.timed_out": "timed_out",
}
_STEP_PAYLOADS = (
    schemas.StepStartedPayload,
    schemas.StepCompletedPayload,
    schemas.StepFailedPayload,
    schemas.OutcomeCheckedPayload,
)
LATEST = datetime.max.replace(tzinfo=UTC)


@dataclass(frozen=True)
class IngestResult:
    response: schemas.IngestResponse
    investigation_id: str | None  # queued by this batch; the caller runs it after the response


def ingest_events(session: Session, execution_id: str, events: list[schemas.IngestEvent]) -> IngestResult:
    # The savepoint makes the batch all-or-nothing: a rejected event leaves nothing behind.
    with session.begin_nested():
        # Locking the execution row serialises concurrent batches for the same execution, which
        # makes the duplicate check below safe and keeps step ordinals gapless.
        execution = session.scalars(
            select(Execution)
            .where(Execution.id == execution_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).one_or_none()
        if execution is None:
            raise not_found("Execution", execution_id)

        timeout_seq = late_events.sweeper_timeout_seq(session, execution)
        new_events = _new_events_in_seq_order(session, execution_id, events, timeout_seq)
        investigation_id = (
            _apply(session, execution, new_events, timeout_seq=timeout_seq) if new_events else None
        )
        response = schemas.IngestResponse(
            accepted=len(new_events),
            duplicates=len(events) - len(new_events),
            execution_status=execution.status,
        )
    session.commit()
    return IngestResult(response, investigation_id)


def _new_events_in_seq_order(
    session: Session, execution_id: str, events: list[schemas.IngestEvent], timeout_seq: int | None
) -> list[tuple[int, int, schemas.IngestEvent]]:
    """(index in the request, seq to store it under, event) for events not stored yet, sorted by seq.

    A seq repeated inside the batch keeps its first occurrence. Duplicates are dropped before any
    other rule runs, so a retried batch is always safe to resend, even after the execution ended.

    `timeout_seq` is that of the sweeper's timeout, if it ended the run (see `late_events`). A sweeper's
    timeout without the mark is not recognised as one. An agent's own event with its seq is refused then,
    because it is not a duplicate, and calling it one would lose it without a word.
    """
    seqs = {event.seq: late_events.stored_seq(event.seq, timeout_seq) for event in events}
    rows = session.execute(
        select(Event.seq, Event.type).where(
            Event.execution_id == execution_id, Event.seq.in_(set(seqs.values()))
        )
    )
    stored: dict[int, str] = {seq: event_type for seq, event_type in rows}
    for event in sorted(events, key=lambda event: event.seq):
        if (
            timeout_seq is None
            and stored.get(event.seq) == "execution.timed_out"
            and event.type != "execution.timed_out"
        ):
            raise ApiError(
                409,
                "execution_already_terminal",
                f"Execution {execution_id} was timed out before this event arrived, and seq {event.seq} is "
                "the timeout's own; the event was not stored.",
                {"execution_status": "timed_out", "rejected_seq": event.seq},
            )
    first_by_seq: dict[int, tuple[int, int, schemas.IngestEvent]] = {}
    for index, event in enumerate(events):
        seq = seqs[event.seq]
        if seq not in stored:
            first_by_seq.setdefault(seq, (index, seq, event))
    return [first_by_seq[seq] for seq in sorted(first_by_seq)]


def stale_timeout_ms(config: dict[str, Any]) -> int:
    """How long an execution may go without an event before it counts as stale."""
    return config.get("timeout_ms") or DEFAULT_TIMEOUT_MS


def time_out_if_stale(session: Session, execution_id: str, now: datetime) -> bool:
    """Time out a running execution that has given no sign of life for its timeout. Used by the sweeper.

    State only ever changes through events, so this appends an `execution.timed_out` event and lets
    the normal terminal path run. The staleness check is repeated under the row lock, because an
    event or a poll may have arrived since the sweeper looked.
    """
    with session.begin_nested():
        execution = session.scalars(
            select(Execution)
            .where(Execution.id == execution_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).one_or_none()
        if execution is None or execution.status != "running":
            return False
        control = control_service.lock_control(session, execution_id)
        held_since, last_poll_at = (control.held_since, control.sdk_last_poll_at) if control else (None, None)
        last_sign = control_service.last_sign_of_life(execution.last_event_at, held_since, last_poll_at)
        timeout_ms = stale_timeout_ms(execution.config)
        idle_ms = milliseconds_between(last_sign, now)
        if idle_ms < timeout_ms:
            return False
        newest = session.execute(
            select(Event.seq, Event.timestamp)
            .where(Event.execution_id == execution_id)
            .order_by(Event.seq.desc())
            .limit(1)
        ).one_or_none()
        last_seq, last_at = newest or (0, execution.started_at)
        # The agent's clock says when the run started, and it may be wrong. So the end is told by that clock too:
        # its last event, and the time that has passed here since. Otherwise the run gets a wrong duration.
        since = min(now - execution.last_event_at, LATEST - last_at)
        event = schemas.ExecutionTimedOut(
            seq=last_seq + 1, type="execution.timed_out", timestamp=last_at + since, payload={}
        )
        stale = StaleInfo(
            last_event_at=execution.last_event_at,
            timeout_ms=timeout_ms,
            idle_ms=idle_ms,
            held=held_since is not None,
            last_poll_at=last_poll_at,
        )
        _apply(session, execution, [(0, event.seq, event)], stale=stale)
    session.commit()
    return True


def _apply(
    session: Session,
    execution: Execution,
    new_events: list[tuple[int, int, schemas.IngestEvent]],
    *,
    stale: StaleInfo | None = None,
    timeout_seq: int | None = None,
) -> str | None:
    """Store and apply the events. Returns the id of the investigation a terminal event queued, if any.

    After the sweeper's timeout, until the agent reports its own end, late events are stored too. Their steps
    start and end as usual, but the run stays as it ended: its status, times, totals, anomalies and controls.
    """
    received_at = utcnow()
    investigation_id = None
    referenced = {
        event.payload.step_id for _, _, event in new_events if isinstance(event.payload, _STEP_PAYLOADS)
    }
    known_steps = {step.id: step for step in session.scalars(select(Step).where(Step.id.in_(referenced)))}
    control_events = [event for _, _, event in new_events if isinstance(event, schemas.ControlEvent)]
    control: RunControl | None = None
    if control_events or any(event.type in TERMINAL_EVENT_STATUS for _, _, event in new_events):
        control = control_service.lock_control(session, execution.id)
    known_interventions = (
        control_service.referenced_interventions(session, execution.id, control_events)
        if control_events
        else {}
    )

    takes_late_events = timeout_seq is not None and not late_events.agent_has_ended(
        session, execution.id, timeout_seq
    )
    for index, seq, event in new_events:
        is_late = takes_late_events and seq > timeout_seq
        if execution.status != "running" and event.type != "log" and not is_late:
            raise ApiError(
                409,
                "execution_already_terminal",
                f"Execution {execution.id} is already {execution.status}; only log events are accepted.",
                {"execution_status": execution.status, "rejected_seq": event.seq},
            )
        payload = _stored_payload(event) if stale is None else late_events.ENDED_BY_GHOSTWATCH
        session.add(
            Event(
                id=ids.new_id(ids.EVENT),
                execution_id=execution.id,
                seq=seq,
                type=event.type,
                timestamp=event.timestamp,
                received_at=received_at,
                payload=payload,
            )
        )
        if isinstance(event, schemas.StepStarted):
            _start_step(session, execution, known_steps, index, event, payload)
        elif isinstance(event, schemas.StepCompleted | schemas.StepFailed):
            _end_step(execution, known_steps, index, event, payload)
        elif isinstance(event, schemas.OutcomeChecked):
            _check_step(execution, known_steps, index, event, payload)
        elif isinstance(event, schemas.ControlEvent):
            control_service.apply_event(
                session, control, known_interventions, index, event, received_at, is_late=is_late
            )
        elif event.type in TERMINAL_EVENT_STATUS and is_late:
            # The agent is done, so everything it had to say is known now. Only then, because a report after
            # every late batch would say little new, and with a paid model it costs money.
            takes_late_events = False
            investigation_id = investigation_engine.queue(session, execution, "auto_failure").id
        elif event.type in TERMINAL_EVENT_STATUS:
            if control is not None:
                control_service.end_run(session, control, event.timestamp)
            investigation_id = _finalize(session, execution, event, payload, stale)

    execution.last_event_at = received_at
    live.announce(session, execution.id)
    return investigation_id


def _stored_payload(event: schemas.IngestEvent) -> dict[str, Any]:
    """The payload as stored in the event log: defaults filled in, oversized fields truncated."""
    payload = event.payload.model_dump(mode="json")
    for field in ("input", "output", "metadata", "expected", "observed"):
        if field in payload:
            payload[field] = truncate_json(payload[field])
    if payload.get("error") is not None:
        payload["error"] = cap_error(payload["error"])
    if isinstance(event, schemas.Log):
        payload["message"] = cap_text(payload["message"], keep="head")
    return payload


def _invalid_step(index: int, message: str) -> ApiError:
    return ApiError(
        422,
        "validation_error",
        "Request validation failed.",
        [{"loc": ["body", "events", index, "payload", "step_id"], "msg": message}],
    )


def _start_step(
    session: Session,
    execution: Execution,
    known_steps: dict[str, Step],
    index: int,
    event: schemas.StepStarted,
    payload: dict[str, Any],
) -> None:
    if event.payload.step_id in known_steps:
        raise _invalid_step(index, f"step {event.payload.step_id} has already been started")
    execution.step_count += 1
    step = Step(
        id=event.payload.step_id,
        execution_id=execution.id,
        parent_step_id=event.payload.parent_step_id,
        ordinal=execution.step_count,
        name=event.payload.name,
        type=event.payload.step_type,
        status="running",
        started_at=event.timestamp,
        input=payload["input"],
        tool_name=event.payload.tool_name,
        model=event.payload.model,
        attempt=event.payload.attempt,
        metadata_=payload["metadata"],
    )
    session.add(step)
    known_steps[step.id] = step


def _end_step(
    execution: Execution,
    known_steps: dict[str, Step],
    index: int,
    event: schemas.StepCompleted | schemas.StepFailed,
    payload: dict[str, Any],
) -> None:
    step = known_steps.get(event.payload.step_id)
    if step is None or step.execution_id != execution.id:
        raise _invalid_step(index, f"step {event.payload.step_id} was never started in this execution")
    if step.status != "running":
        raise _invalid_step(index, f"step {event.payload.step_id} is already {step.status}")
    step.ended_at = event.timestamp
    step.duration_ms = milliseconds_between(step.started_at, event.timestamp)
    step.output = payload["output"]
    if isinstance(event, schemas.StepCompleted):
        step.status = "completed"
        step.tokens_input = event.payload.tokens_input
        step.tokens_output = event.payload.tokens_output
        step.metadata_ = _merged_metadata(step.metadata_, payload["metadata"])
    else:
        step.status = "failed"
        step.error = payload["error"]


def _check_step(
    execution: Execution,
    known_steps: dict[str, Step],
    index: int,
    event: schemas.OutcomeChecked,
    payload: dict[str, Any],
) -> None:
    step = known_steps.get(event.payload.step_id)
    if step is None or step.execution_id != execution.id:
        raise _invalid_step(index, f"step {event.payload.step_id} was never started in this execution")
    if step.status == "running":
        raise _invalid_step(index, f"step {event.payload.step_id} has not ended, so it can't be checked yet")
    if step.outcome is not None:
        raise _invalid_step(index, f"step {event.payload.step_id} has already been checked")
    step.outcome = outcomes.outcome_of(step.status, payload, format_timestamp(event.timestamp))


def _merged_metadata(started: dict[str, Any], completed: dict[str, Any]) -> dict[str, Any]:
    """Metadata from step.completed is laid over the metadata from step.started."""
    if not completed:
        return started
    if started.get("_truncated") is True or completed.get("_truncated") is True:
        return completed  # a truncation marker cannot be merged key by key; the later value wins
    return truncate_json({**started, **completed})


def _has_severe_anomaly(session: Session, execution: Execution) -> bool:
    severe = [severity for severity, rank in SEVERITY_RANK.items() if rank >= SEVERITY_RANK["high"]]
    query = select(Anomaly.id).where(Anomaly.execution_id == execution.id, Anomaly.severity.in_(severe))
    return session.scalar(query.limit(1)) is not None


def _investigated_before(session: Session, execution: Execution) -> bool:
    """Whether the agent's last investigation was about a run with the same problems, and nobody has settled them.

    An agent with a lasting problem or change raises the same anomalies in every run. Another report would
    say the same, and with a paid model it costs money.
    """
    last = session.scalar(
        select(Execution)
        .join(Investigation, Investigation.execution_id == Execution.id)
        .where(
            Execution.agent_id == execution.agent_id,
            Execution.id != execution.id,
            Investigation.status != "failed",
        )
        .order_by(Investigation.created_at.desc(), Investigation.id.desc())
        .limit(1)
    )
    return last is not None and not anomaly_engine.has_new_problem(session, execution, last)


def _finalize(
    session: Session,
    execution: Execution,
    event: schemas.IngestEvent,
    payload: dict[str, Any],
    stale: StaleInfo | None,
) -> str | None:
    """Apply a terminal event: status, end time, duration, token totals and cost, then run the anomaly rules."""
    execution.status = TERMINAL_EVENT_STATUS[event.type]
    execution.ended_at = event.timestamp
    execution.duration_ms = milliseconds_between(execution.started_at, event.timestamp)
    if isinstance(event, schemas.ExecutionCompleted):
        execution.output = payload["output"]
    elif isinstance(event, schemas.ExecutionFailed):
        execution.error = payload["error"]
    else:
        execution.error = _timeout_error(execution.duration_ms)

    # SUM ignores NULLs and is NULL when no step reported tokens: unknown stays unknown.
    execution.tokens_input, execution.tokens_output = session.execute(
        select(func.sum(Step.tokens_input), func.sum(Step.tokens_output)).where(
            Step.execution_id == execution.id
        )
    ).one()
    # Cost needs each step's own model, so it is priced step by step. None unless every step that
    # reported tokens can be priced: a partial sum is never stored as the total.
    execution.cost_usd = pricing.execution_cost(
        session.execute(
            select(Step.model, Step.tokens_input, Step.tokens_output).where(
                Step.execution_id == execution.id,
                or_(Step.tokens_input.is_not(None), Step.tokens_output.is_not(None)),
            )
        ).all()
    )

    anomaly_engine.evaluate(session, execution, stale=stale)

    # Investigate every failure, and every run with an anomaly of high severity or above, also if the sweeper
    # raised it while the run was still going. But don't investigate the same problem in run after run.
    trigger = None
    if execution.status in ("failed", "timed_out"):
        trigger = "auto_failure"
    elif _has_severe_anomaly(session, execution) and not _investigated_before(session, execution):
        trigger = "auto_anomaly"
    investigation_id = investigation_engine.queue(session, execution, trigger).id if trigger else None

    # If this execution is the run of a replay, the replay is now complete and can be compared.
    replay_service.complete_for_execution(session, execution)
    return investigation_id


def _timeout_error(duration_ms: int) -> dict[str, Any]:
    return {
        "type": "TimeoutError",
        "message": f"Execution timed out after {duration_ms} ms.",
        "stacktrace": None,
    }
