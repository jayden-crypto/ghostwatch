"""Who has control of a run, and how it passes from one person to another.

A controller link gives the right to have control, and one person at a time has it. They keep it while
they are away, until somebody else takes it. The agent never notices any of this: the control state and
the requests already made stay as they are.
"""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from app import models
from app.errors import ApiError, not_found
from app.schemas.common import Page
from app.schemas.run_control import ControlChange, RunControl
from app.services import live
from app.services.control import (
    current_controller,
    get_control,
    lock_control,
    lock_execution,
    participant_ref,
    require_control,
    require_running,
    run_of,
    still_seated,
)
from app.services.executions import get_execution
from app.services.presence import here_for_another_ms
from app.timeutil import utcnow


def request_control(session: Session, participant: models.Participant) -> RunControl:
    """Take control if nobody has it or whoever has it is away. Otherwise wait for it."""
    with session.begin_nested():
        control = _lock(session, participant)
        now = utcnow()
        if not _find(session, control.execution_id, participant.id, now)[1]:
            raise ApiError(
                409, "conflict", "Your link has ended, or this browser has joined through another link since."
            )
        current = current_controller(session, control.execution_id)
        if current is None or (current.id != participant.id and here_for_another_ms(current, now) == 0):
            _give(session, control, participant, "taken", current, now)
        elif current.id != participant.id and participant.control_requested_at is None:
            participant.control_requested_at = now
            control.revision += 1
            live.announce(session, control.execution_id)
    session.commit()
    return get_control(session, control.execution_id)


def hand_off(session: Session, participant: models.Participant, to_id: str) -> RunControl:
    """Give control to somebody who may have it, whether they asked or not. To oneself: nothing changes."""
    with session.begin_nested():
        control = _lock(session, participant)
        require_control(session, control.execution_id, participant)
        now = utcnow()
        to, may_have_control = _find(session, control.execution_id, to_id, now)
        if to.id != participant.id:
            if not may_have_control:
                raise ApiError(
                    409,
                    "conflict",
                    "They can't have control: they joined with a viewer link, their link has ended, or their "
                    "browser has joined through another link since.",
                )
            _give(session, control, to, "handed_off", participant, now)
    session.commit()
    return get_control(session, control.execution_id)


def release(session: Session, participant: models.Participant) -> RunControl:
    """Give control up without naming anybody. Whoever is waiting for it has to ask again."""
    with session.begin_nested():
        control = _lock(session, participant)
        require_control(session, control.execution_id, participant)
        _change(session, control, "released", None, participant, utcnow())
    session.commit()
    return get_control(session, control.execution_id)


def take_if_free(session: Session, participant: models.Participant, now: datetime) -> None:
    """For somebody who just got a new seat. The caller has locked the run, and commits."""
    execution_id = run_of(session, participant)
    execution, control = session.get(models.Execution, execution_id), lock_control(session, execution_id)
    if execution.status == "running" and current_controller(session, execution_id) is None:
        _give(session, control, participant, "joined", None, now)


def list_changes(session: Session, execution_id: str, *, limit: int, offset: int) -> Page[ControlChange]:
    """Everybody who got control or gave it up, oldest first."""
    get_execution(session, execution_id)
    of_this_run = models.ControlChange.execution_id == execution_id
    total = session.scalar(select(func.count()).select_from(models.ControlChange).where(of_this_run))
    controller, previous = aliased(models.Participant), aliased(models.Participant)
    rows = session.execute(
        select(models.ControlChange, controller, previous)
        .outerjoin(controller, controller.id == models.ControlChange.controller_id)
        .outerjoin(previous, previous.id == models.ControlChange.previous_controller_id)
        .where(of_this_run)
        .order_by(models.ControlChange.ordinal)
        .limit(limit)
        .offset(offset)
    ).all()
    items = [
        ControlChange(
            ordinal=change.ordinal,
            changed_at=change.changed_at,
            reason=change.reason,
            controller=participant_ref(got_it) if got_it else None,
            previous_controller=participant_ref(had_it) if had_it else None,
        )
        for change, got_it, had_it in rows
    ]
    return Page(items=items, total=total, limit=limit, offset=offset)


def _lock(session: Session, participant: models.Participant) -> models.RunControl:
    """Lock the run this person joined, once it is clear that they may control it and that it still runs."""
    if participant.role != "controller":
        raise ApiError(403, "forbidden", "A viewer link does not give the right to control the run.")
    execution = lock_execution(session, run_of(session, participant))
    require_running(execution)
    return lock_control(session, execution.id)


def _find(
    session: Session, execution_id: str, participant_id: str, now: datetime
) -> tuple[models.Participant, bool]:
    """Somebody who joined this run, as they are now that it is locked, and whether they can have control."""
    row = session.execute(
        select(models.Participant, still_seated(now) & (models.Participant.role == "controller"))
        .join(models.ShareLink, models.ShareLink.id == models.Participant.share_link_id)
        .where(models.Participant.id == participant_id, models.ShareLink.execution_id == execution_id)
        .execution_options(populate_existing=True)
    ).one_or_none()
    if row is None:
        raise not_found("Participant", participant_id)
    person, can_have_control = row
    return person, can_have_control


def _give(
    session: Session,
    control: models.RunControl,
    to: models.Participant,
    reason: str,
    previous: models.Participant | None,
    now: datetime,
) -> None:
    to.control_requested_at = None
    _change(session, control, reason, to, previous, now)


def _change(
    session: Session,
    control: models.RunControl,
    reason: str,
    controller: models.Participant | None,
    previous: models.Participant | None,
    now: datetime,
) -> None:
    last = session.scalar(
        select(func.coalesce(func.max(models.ControlChange.ordinal), 0)).where(
            models.ControlChange.execution_id == control.execution_id
        )
    )
    session.add(
        models.ControlChange(
            execution_id=control.execution_id,
            ordinal=last + 1,
            changed_at=now,
            reason=reason,
            controller_id=controller.id if controller else None,
            previous_controller_id=previous.id if previous else None,
        )
    )
    control.controller_id = controller.id if controller else None
    control.revision += 1
    live.announce(session, control.execution_id)
