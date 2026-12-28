"""Who is on a run right now (contract §14, "Here or away").

People come and go all the time, so this is kept apart from the run's control state: nothing here wakes
a stream or moves `control_revision`. A page learns it from the answer to its own heartbeat.
"""

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models
from app.schemas.run_control import Presence
from app.services.control import current_controller, participant_ref
from app.services.executions import get_execution
from app.timeutil import milliseconds_between, utcnow

HERE_FOR_MS = 30_000  # after a sign of life; for the controller, this is the lease


def sign_of_life(session: Session, participant: models.Participant) -> None:
    """Note that this person is here. Committed at once, so it holds whatever becomes of their request."""
    participant.last_seen_at = utcnow()
    session.commit()


def get_presence(session: Session, execution_id: str, now: datetime | None = None) -> Presence:
    execution = get_execution(session, execution_id)
    now = now or utcnow()
    people = session.scalars(
        select(models.Participant)
        .join(models.ShareLink, models.ShareLink.id == models.Participant.share_link_id)
        .where(
            models.ShareLink.execution_id == execution_id,
            models.ShareLink.revoked_at.is_(None),
            models.ShareLink.expires_at > now,
            models.Participant.left_at.is_(None),
            models.Participant.last_seen_at > now - timedelta(milliseconds=HERE_FOR_MS),
        )
        .order_by(models.Participant.joined_at, models.Participant.id)
    )
    controller = current_controller(session, execution_id) if execution.status == "running" else None
    return Presence(
        execution_id=execution_id,
        people=[participant_ref(person) for person in people],
        lease_remaining_ms=here_for_another_ms(controller, now) if controller else None,
    )


def here_for_another_ms(participant: models.Participant, now: datetime) -> int:
    """Until they count as away, unless they are heard from again. At 0, others may take their control."""
    return max(HERE_FOR_MS - milliseconds_between(participant.last_seen_at, now), 0)
