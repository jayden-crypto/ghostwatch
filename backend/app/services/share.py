"""Share links: who may join a run from outside, and with which rights.

A link's token and a participant's cookie are random 256-bit secrets, so a plain SHA-256 is enough to
store them safely, and looking one up by its hash gives nothing away. Everything a participant can
reach is the one run of their link: the run always comes from the secret, never from the request.
"""

import hashlib
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import ids, models
from app.errors import ApiError, not_found
from app.schemas.common import Page
from app.schemas.run_control import (
    ShareLink,
    ShareLinkCreate,
    ShareLinkCreated,
    ShareSession,
)
from app.services import live
from app.services.control import participant_ref
from app.timeutil import utcnow

TOKEN_PREFIX = "gws_"


@dataclass(frozen=True)
class Seat:
    """A participant with a valid cookie, and the link they joined through."""

    participant: models.Participant
    link: models.ShareLink


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _is_active(link: models.ShareLink, now: datetime) -> bool:
    return link.revoked_at is None and link.expires_at > now


# -- the run's owner, on the main API ----------------------------------------------------------


def create_link(
    session: Session, execution_id: str, body: ShareLinkCreate, public_origin: str
) -> ShareLinkCreated:
    # The lock keeps two requests from both finding no controller link, and the run from ending now.
    execution = session.scalars(
        select(models.Execution)
        .where(models.Execution.id == execution_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if execution is None:
        raise not_found("Execution", execution_id)
    now = utcnow()
    if body.role == "controller":
        _check_controller_link_allowed(session, execution, now)
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    link = models.ShareLink(
        id=ids.new_id(ids.SHARE_LINK),
        execution_id=execution_id,
        role=body.role,
        label=body.label,
        token_hash=_hash(token),
        created_at=now,
        expires_at=now + timedelta(milliseconds=body.expires_in_ms),
    )
    session.add(link)
    session.commit()
    join_path = f"/live#t={token}"
    return ShareLinkCreated(
        link=_build_links(session, [link])[0],
        token=token,
        join_path=join_path,
        join_url=public_origin.rstrip("/") + join_path if public_origin else None,
    )


def _check_controller_link_allowed(session: Session, execution: models.Execution, now: datetime) -> None:
    if session.get(models.RunControl, execution.id) is None:
        raise ApiError(
            409,
            "run_not_controllable",
            f"Execution {execution.id} was not started with controllable: true.",
        )
    if execution.status != "running":
        raise ApiError(
            409,
            "execution_already_terminal",
            f"Execution {execution.id} is already {execution.status}.",
            {"execution_status": execution.status},
        )
    controller_links = (
        models.ShareLink.execution_id == execution.id,
        models.ShareLink.role == "controller",
        models.ShareLink.revoked_at.is_(None),
    )
    # An expired link gives no rights any more, so it must not stand in the way of a new one.
    session.execute(
        update(models.ShareLink)
        .where(*controller_links, models.ShareLink.expires_at <= now)
        .values(revoked_at=models.ShareLink.expires_at)
    )
    active = session.scalar(select(models.ShareLink.id).where(*controller_links))
    if active is not None:
        raise ApiError(
            409,
            "controller_link_exists",
            f"Execution {execution.id} already has a controller link. Revoke it to make a new one.",
            {"link_id": active},
        )


def list_links(session: Session, execution_id: str, *, limit: int, offset: int) -> Page[ShareLink]:
    if session.get(models.Execution, execution_id) is None:
        raise not_found("Execution", execution_id)
    of_this_run = models.ShareLink.execution_id == execution_id
    total = session.scalar(select(func.count()).select_from(models.ShareLink).where(of_this_run))
    links = session.scalars(
        select(models.ShareLink)
        .where(of_this_run)
        .order_by(models.ShareLink.created_at.desc(), models.ShareLink.id)
        .limit(limit)
        .offset(offset)
    ).all()
    return Page(items=_build_links(session, links), total=total, limit=limit, offset=offset)


def revoke_link(session: Session, execution_id: str, link_id: str) -> ShareLink:
    link = session.scalars(
        select(models.ShareLink)
        .where(models.ShareLink.id == link_id, models.ShareLink.execution_id == execution_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if link is None:
        raise not_found("Share link", link_id)
    if link.revoked_at is None:
        link.revoked_at = utcnow()
        live.announce(session, execution_id)  # so that open streams of this link end at once
    session.commit()
    return _build_links(session, [link])[0]


def _build_links(session: Session, links: Sequence[models.ShareLink]) -> list[ShareLink]:
    link_ids = [link.id for link in links]
    counts = dict(
        session.execute(
            select(models.Participant.share_link_id, func.count())
            .where(models.Participant.share_link_id.in_(link_ids))
            .group_by(models.Participant.share_link_id)
        ).all()
    )
    controllers = {
        participant.share_link_id: participant
        for participant in session.scalars(
            select(models.Participant).where(
                models.Participant.share_link_id.in_(link_ids), models.Participant.role == "controller"
            )
        )
    }
    return [
        ShareLink(
            id=link.id,
            execution_id=link.execution_id,
            role=link.role,
            label=link.label,
            created_at=link.created_at,
            expires_at=link.expires_at,
            revoked_at=link.revoked_at,
            claimed_by=participant_ref(controllers[link.id]) if link.id in controllers else None,
            participant_count=counts.get(link.id, 0),
        )
        for link in links
    ]


# -- people outside, on the share gateway ------------------------------------------------------


def _unauthorized(message: str) -> ApiError:
    return ApiError(401, "unauthorized", message)


def link_for_token(session: Session, token: str | None) -> models.ShareLink:
    link = (
        session.scalars(
            select(models.ShareLink).where(models.ShareLink.token_hash == _hash(token))
        ).one_or_none()
        if token
        else None
    )
    if link is None or not _is_active(link, utcnow()):
        raise _unauthorized("This share link is missing, invalid, expired or revoked.")
    return link


def seat_for_cookie(session: Session, secret: str | None) -> Seat:
    row = (
        session.execute(
            select(models.Participant, models.ShareLink)
            .join(models.ShareLink, models.ShareLink.id == models.Participant.share_link_id)
            .where(models.Participant.secret_hash == _hash(secret))
            .execution_options(populate_existing=True)
        ).one_or_none()
        if secret
        else None
    )
    if row is None or not _is_active(row.ShareLink, utcnow()):
        raise _unauthorized("Join with a share link first, or ask for a new one if yours has ended.")
    return Seat(row.Participant, row.ShareLink)


def join(session: Session, link: models.ShareLink, secret: str | None, display_name: str) -> tuple[Seat, str]:
    """Take a seat. Returns it with the secret for the cookie.

    A browser that already has a seat on this link gets the same one back, under the name it was
    taken with. A seat it has on another link is given up. A controller link has one seat: whoever
    takes it first.
    """
    # Locked, so that two people cannot both find the controller's seat free.
    session.refresh(link, with_for_update=True)
    if not _is_active(link, utcnow()):
        raise _unauthorized("This share link is missing, invalid, expired or revoked.")
    now = utcnow()
    old = (
        session.scalars(
            select(models.Participant).where(
                models.Participant.secret_hash == _hash(secret), models.Participant.left_at.is_(None)
            )
        ).one_or_none()
        if secret
        else None
    )
    if old is not None and old.share_link_id == link.id:
        old.last_seen_at = now
        session.commit()
        return Seat(old, link), secret
    if link.role == "controller" and session.scalar(
        select(models.Participant.id).where(models.Participant.share_link_id == link.id)
    ):
        raise ApiError(
            409,
            "controller_link_claimed",
            "This controller link has already been claimed by another participant. "
            "Ask the run's owner for a new link.",
        )
    secret = secrets.token_urlsafe(32)
    participant = models.Participant(
        id=ids.new_id(ids.PARTICIPANT),
        share_link_id=link.id,
        role=link.role,
        display_name=display_name,
        secret_hash=_hash(secret),
        joined_at=now,
        last_seen_at=now,
    )
    session.add(participant)
    if old is not None:
        old.left_at = now
    if link.role == "controller":
        live.announce(session, link.execution_id)  # the run has a controller now
    session.commit()
    return Seat(participant, link), secret


def build_session(session: Session, seat: Seat) -> ShareSession:
    agent_name = session.scalar(
        select(models.Agent.name)
        .join(models.Execution, models.Execution.agent_id == models.Agent.id)
        .where(models.Execution.id == seat.link.execution_id)
    )
    return ShareSession(
        participant=participant_ref(seat.participant),
        execution_id=seat.link.execution_id,
        agent_name=agent_name,
        link_expires_at=seat.link.expires_at,
    )
