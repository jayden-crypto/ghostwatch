"""Run control: what people ask of a running agent, and what the agent's own events confirm.

A person's request is an intervention: one audit row and, for pause and resume, a new requested
state. The SDK fetches it with the command poll, acts on it at a checkpoint and says so with a
`control.*` event. A request is only ever shown as done because of that event.

Lock order, everywhere: a share link, the execution row, its run_controls row, then its participants and
interventions. The
command poll starts at run_controls, so it never waits for a batch that only touches the execution. It
must therefore not touch the execution row either, not even through a foreign key check.
"""

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import ColumnElement, and_, func, select, update
from sqlalchemy.orm import Session

from app import ids, models
from app.errors import ApiError
from app.schemas import events as event_schemas
from app.schemas.common import Page
from app.schemas.run_control import (
    Command,
    CommandBatch,
    ControlRequest,
    Intervention,
    InterventionCreate,
    ParticipantRef,
    RunControl,
)
from app.services import live
from app.services.executions import get_execution
from app.timeutil import milliseconds_between, utcnow

# The states each action is allowed from. An instruction is allowed from every state and changes none.
ALLOWED_FROM = {
    # Also while a resume is on its way, and after a pause that ran out: somebody who wants the agent to stop must
    # always be able to say so.
    "pause": ("running", "resume_requested", "pause_expired"),
    "resume": ("pause_requested", "paused", "pause_expired"),
}
REQUESTED_STATE = {"pause": "pause_requested", "resume": "resume_requested"}

# What kind of intervention each event may refer to.
EVENT_ACTION = {
    "control.paused": "pause",
    "control.resumed": "resume",
    "control.pause_expired": "pause",
    "control.instruction_received": "instruct",
    "control.instruction_read": "instruct",
}
UNCONFIRMED = ("sent", "delivered")


def lock_execution(session: Session, execution_id: str) -> models.Execution:
    """The run itself, locked until the transaction ends.

    Ingestion holds this lock while it ends a run, so nothing a person does can slip in behind the end.
    """
    return session.scalars(
        select(models.Execution)
        .where(models.Execution.id == execution_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()


def lock_control(session: Session, execution_id: str) -> models.RunControl | None:
    """The run's control row, locked until the transaction ends. None when the run is not controllable."""
    return session.scalars(
        select(models.RunControl)
        .where(models.RunControl.execution_id == execution_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()


# -- people ------------------------------------------------------------------------------------


def create_intervention(
    session: Session, participant: models.Participant, body: InterventionCreate
) -> tuple[Intervention, bool]:
    """Record what a participant asks of the run they joined. Returns (the row, whether it is new).

    Repeating a `client_request_id` returns the original row and changes nothing, so a client that
    lost the response can safely send its request again, even after the run has ended.
    """
    if participant.role != "controller":
        raise ApiError(403, "forbidden", "Only the run's controller can pause, resume or instruct it.")
    with session.begin_nested():
        execution = lock_execution(session, run_of(session, participant))
        row = session.scalars(
            select(models.Intervention).where(
                models.Intervention.participant_id == participant.id,
                models.Intervention.client_request_id == body.client_request_id,
            )
        ).one_or_none()
        created = row is None
        if created:
            row = _new_intervention(session, execution, participant, body)
            live.announce(session, execution.id)
    session.commit()
    return _to_schema(row, participant), created


def _new_intervention(
    session: Session,
    execution: models.Execution,
    participant: models.Participant,
    body: InterventionCreate,
) -> models.Intervention:
    control = lock_control(session, execution.id)
    if control is None:
        raise _not_controllable(execution.id)
    require_running(execution)
    require_control(session, execution.id, participant)
    before = control.state
    if before not in ALLOWED_FROM.get(body.action, (before,)):
        raise ApiError(
            409,
            "invalid_control_transition",
            f"Cannot {body.action} a run whose control state is {before}.",
            {"control_state": before},
        )
    control.state = REQUESTED_STATE.get(body.action, before)
    control.revision += 1
    row = models.Intervention(
        id=ids.new_id(ids.INTERVENTION),
        execution_id=execution.id,
        ordinal=_last_ordinal(session, execution.id) + 1,
        participant_id=participant.id,
        client_request_id=body.client_request_id,
        action=body.action,
        text=body.text,
        created_at=utcnow(),
        control_state_before=before,
        control_state_after=control.state,
    )
    session.add(row)
    return row


def run_of(session: Session, participant: models.Participant) -> str:
    return session.scalar(
        select(models.ShareLink.execution_id).where(models.ShareLink.id == participant.share_link_id)
    )


def require_running(execution: models.Execution) -> None:
    if execution.status != "running":
        raise ApiError(
            409,
            "execution_already_terminal",
            f"Execution {execution.id} is already {execution.status}.",
            {"execution_status": execution.status},
        )


def still_seated(now: datetime) -> ColumnElement[bool]:
    """In a query of participants joined to their links: this person can still have control or wait for it.

    Both end with the link, and when their browser takes a seat on another one. Nothing is written then:
    it follows from here, and `live.get_hint` counts it.
    """
    return and_(
        models.ShareLink.revoked_at.is_(None),
        models.ShareLink.expires_at > now,
        models.Participant.left_at.is_(None),
    )


def current_controller(session: Session, execution_id: str) -> models.Participant | None:
    """Who has control of the run. They may be away: that alone does not end it."""
    return session.scalars(
        select(models.Participant)
        .join(models.RunControl, models.RunControl.controller_id == models.Participant.id)
        .join(models.ShareLink, models.ShareLink.id == models.Participant.share_link_id)
        .where(models.RunControl.execution_id == execution_id, still_seated(utcnow()))
        .execution_options(populate_existing=True)
    ).one_or_none()


def require_control(session: Session, execution_id: str, participant: models.Participant) -> None:
    controller = current_controller(session, execution_id)
    if controller is None or controller.id != participant.id:
        raise ApiError(
            409,
            "not_in_control",
            f"You don't have control of this run. {'Somebody else' if controller else 'Nobody'} has.",
            {"controller": participant_ref(controller).model_dump(mode="json") if controller else None},
        )


def _control_requests(session: Session, execution_id: str) -> list[ControlRequest]:
    """Who is waiting for control, in the order they asked."""
    waiting = session.scalars(
        select(models.Participant)
        .join(models.ShareLink, models.ShareLink.id == models.Participant.share_link_id)
        .where(
            models.ShareLink.execution_id == execution_id,
            models.Participant.control_requested_at.is_not(None),
            still_seated(utcnow()),
        )
        .order_by(models.Participant.control_requested_at, models.Participant.id)
        .execution_options(populate_existing=True)  # they may have asked again since this session saw them
    )
    return [
        ControlRequest(participant=participant_ref(person), requested_at=person.control_requested_at)
        for person in waiting
    ]


def get_control(session: Session, execution_id: str) -> RunControl:
    execution = get_execution(session, execution_id)
    control = session.get(models.RunControl, execution_id)
    controller = current_controller(session, execution_id)
    held = control is not None and control.state == "paused"
    return RunControl(
        execution_id=execution_id,
        controllable=control is not None,
        state=control.state if control else None,
        paused_ms=control.paused_ms if control else 0,
        paused_since=control.held_since if held else None,
        held_before=control.held_before if held else None,
        sdk_last_poll_at=control.sdk_last_poll_at if control else None,
        controller=participant_ref(controller) if controller else None,
        control_requests=_control_requests(session, execution_id) if execution.status == "running" else [],
        last_intervention_ordinal=_last_ordinal(session, execution_id),
    )


def list_interventions(session: Session, execution_id: str, *, limit: int, offset: int) -> Page[Intervention]:
    """The audit trail of a run, oldest first."""
    get_execution(session, execution_id)
    total = session.scalar(
        select(func.count())
        .select_from(models.Intervention)
        .where(models.Intervention.execution_id == execution_id)
    )
    rows = session.execute(
        select(models.Intervention, models.Participant)
        .join(models.Participant, models.Participant.id == models.Intervention.participant_id)
        .where(models.Intervention.execution_id == execution_id)
        .order_by(models.Intervention.ordinal)
        .limit(limit)
        .offset(offset)
    ).all()
    items = [_to_schema(row, participant) for row, participant in rows]
    return Page(items=items, total=total, limit=limit, offset=offset)


# -- the SDK -----------------------------------------------------------------------------------


def poll_commands(session: Session, execution_id: str, after_ordinal: int) -> CommandBatch:
    """The commands after `after_ordinal`, marked as delivered. The poll itself is a sign of life."""
    control = lock_control(session, execution_id)
    if control is None:
        get_execution(session, execution_id)  # 404 when there is no such run at all
        raise _not_controllable(execution_id)
    now = utcnow()
    rows = session.scalars(
        select(models.Intervention)
        .where(models.Intervention.execution_id == execution_id, models.Intervention.ordinal > after_ordinal)
        .order_by(models.Intervention.ordinal)
        .execution_options(populate_existing=True)
    ).all()
    # Both changes to `control` go out in one UPDATE. For a row this transaction has already updated once,
    # Postgres checks the foreign key again, and that waits for the execution row, against the lock order.
    control.sdk_last_poll_at = now
    new = [row for row in rows if row.delivered_at is None]
    for row in new:
        row.delivered_at = now
        if row.status == "sent":
            row.status = "delivered"
    if new:  # an idle poll comes every second and must not wake anybody
        control.revision += 1
        live.announce(session, execution_id)
    session.commit()
    return CommandBatch(
        execution_id=execution_id,
        control_state=control.state,
        commands=[
            Command(
                intervention_id=row.id,
                ordinal=row.ordinal,
                action=row.action,
                text=row.text,
                created_at=row.created_at,
            )
            for row in rows
        ],
    )


def last_sign_of_life(
    last_event_at: datetime, held_since: datetime | None, last_poll_at: datetime | None
) -> datetime:
    """When the run was last known to be alive (contract §8, stale_execution).

    An agent held at a checkpoint has nothing to report, so its SDK's polls count as well. For every
    other run only events do: a poll comes from a background thread and proves no progress.
    """
    if held_since is None or last_poll_at is None:
        return last_event_at
    return max(last_event_at, last_poll_at)


# -- ingestion (the caller holds the execution row's lock) -------------------------------------


def referenced_interventions(
    session: Session, execution_id: str, events: Sequence[event_schemas.ControlEvent]
) -> dict[str, models.Intervention]:
    """This execution's interventions that the events refer to, by id."""
    referenced = {intervention_id for event in events for intervention_id in _intervention_ids(event)}
    rows = session.scalars(
        select(models.Intervention)
        .where(models.Intervention.id.in_(referenced), models.Intervention.execution_id == execution_id)
        .execution_options(populate_existing=True)
    )
    return {row.id: row for row in rows}


def apply_event(
    session: Session,
    control: models.RunControl | None,
    known: dict[str, models.Intervention],
    index: int,
    event: event_schemas.ControlEvent,
    received_at: datetime,
    *,
    is_late: bool = False,
) -> None:
    """Contract §5 rules 7 and 8: confirm the interventions an event is about and follow its state.

    One that arrives after the run was timed out is only checked: `end_run` has closed the controls.
    """
    if control is None:
        raise _invalid(index, "this execution is not controllable")
    rows = []
    for intervention_id in _intervention_ids(event):
        row = known.get(intervention_id)
        if row is None:
            raise _invalid(index, f"intervention {intervention_id} does not belong to this execution")
        if row.action != EVENT_ACTION[event.type]:
            raise _invalid(index, f"{event.type} cannot refer to {intervention_id}, which is {row.action}")
        rows.append(row)
    if is_late:
        return
    control.revision += 1

    if isinstance(event, event_schemas.ControlInstructionRead):
        for row in rows:
            if row.read_at is None:
                row.read_at, row.read_by_seq = received_at, event.seq
        return

    (row,) = rows
    if row.confirmed_at is None:
        row.confirmed_at, row.confirmed_by_seq = received_at, event.seq
        if row.status in UNCONFIRMED:
            row.status = "confirmed"

    if isinstance(event, event_schemas.ControlPaused):
        control.held_since = event.timestamp
        control.held_before = event.payload.before.model_dump(mode="json")
        _follow(session, control, row, "paused")
    elif isinstance(event, event_schemas.ControlPauseExpired):
        _end_hold(control, event.payload.paused_ms)
        _follow(session, control, row, "pause_expired")
    elif isinstance(event, event_schemas.ControlResumed):
        _end_hold(control, event.payload.paused_ms)
        _follow(session, control, row, "running")
        # A pause this resume overtook before it took effect was never confirmed, and never will be.
        session.execute(
            update(models.Intervention)
            .where(
                models.Intervention.execution_id == row.execution_id,
                models.Intervention.action == "pause",
                models.Intervention.ordinal < row.ordinal,
                models.Intervention.status.in_(UNCONFIRMED),
            )
            .values(status="cancelled")
        )


def end_run(session: Session, control: models.RunControl, ended_at: datetime) -> None:
    """The run has ended: count a hold that was still open, and close what was never applied.

    The state stays what it was, for good: no request is accepted any more, and no event changes it.
    """
    control.revision += 1
    if control.held_since is not None:
        _end_hold(control, milliseconds_between(control.held_since, ended_at))
    session.execute(
        update(models.Intervention)
        .where(
            models.Intervention.execution_id == control.execution_id,
            models.Intervention.status.in_(UNCONFIRMED),
        )
        .values(status="not_applied")
    )


def _follow(session: Session, control: models.RunControl, row: models.Intervention, state: str) -> None:
    """Take the state that an event about `row` reports, unless somebody has asked for a pause or a resume since.

    The event was on its way then, and taking its state would hide the newer request.
    """
    newer = select(models.Intervention.id).where(
        models.Intervention.execution_id == row.execution_id,
        models.Intervention.action.in_(REQUESTED_STATE),
        models.Intervention.ordinal > row.ordinal,
    )
    if session.scalar(newer.limit(1)) is None:
        control.state = state


def _end_hold(control: models.RunControl, paused_ms: int) -> None:
    control.held_since = None
    control.held_before = None
    control.paused_ms += paused_ms


# -- helpers -----------------------------------------------------------------------------------


def _intervention_ids(event: event_schemas.ControlEvent) -> list[str]:
    if isinstance(event, event_schemas.ControlInstructionRead):
        return event.payload.intervention_ids
    return [event.payload.intervention_id]


def _last_ordinal(session: Session, execution_id: str) -> int:
    return session.scalar(
        select(func.coalesce(func.max(models.Intervention.ordinal), 0)).where(
            models.Intervention.execution_id == execution_id
        )
    )


def participant_ref(participant: models.Participant) -> ParticipantRef:
    return ParticipantRef(
        id=participant.id,
        display_name=participant.display_name,
        name_verified=False,
        role=participant.role,
    )


def _to_schema(row: models.Intervention, participant: models.Participant) -> Intervention:
    return Intervention(
        id=row.id,
        execution_id=row.execution_id,
        ordinal=row.ordinal,
        action=row.action,
        text=row.text,
        actor=participant_ref(participant),
        created_at=row.created_at,
        control_state_before=row.control_state_before,
        control_state_after=row.control_state_after,
        status=row.status,
        delivered_at=row.delivered_at,
        confirmed_at=row.confirmed_at,
        confirmed_by_seq=row.confirmed_by_seq,
        read_at=row.read_at,
        read_by_seq=row.read_by_seq,
    )


def _not_controllable(execution_id: str) -> ApiError:
    return ApiError(
        409, "run_not_controllable", f"Execution {execution_id} was not started with controllable: true."
    )


def _invalid(index: int, message: str) -> ApiError:
    return ApiError(
        422,
        "validation_error",
        "Request validation failed.",
        [{"loc": ["body", "events", index, "payload"], "msg": message}],
    )
