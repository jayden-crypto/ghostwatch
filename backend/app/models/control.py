"""Human control of a run: who may join it, what they asked for, and the state that led to."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class RunControl(Base):
    """The control state of one controllable execution. An execution without a row is not controllable.

    It has its own table because the SDK's poll writes to it every second: that must not rewrite the
    execution row, or wait for the lock ingestion holds on it.
    """

    __tablename__ = "run_controls"
    __table_args__ = (
        CheckConstraint(
            "state IN ('running', 'pause_requested', 'paused', 'resume_requested', 'pause_expired')",
            name="ck_run_controls_state",
        ),
    )

    execution_id: Mapped[str] = mapped_column(Text, ForeignKey("executions.id"), primary_key=True)
    state: Mapped[str] = mapped_column(Text, default="running", server_default=text("'running'"))
    paused_ms: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    # Set while the agent is really being held at a checkpoint, whatever has been requested since.
    held_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sdk_last_poll_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Raised by every write to this row or to the run's interventions, except a poll that delivers nothing.
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    held_before: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    # Who got control last. They only have it for as long as their seat counts: see
    # app.services.control.current_controller.
    controller_id: Mapped[str | None] = mapped_column(Text, ForeignKey("participants.id"))


class ShareLink(Base):
    __tablename__ = "share_links"
    __table_args__ = (
        CheckConstraint("role IN ('viewer', 'controller')", name="ck_share_links_role"),
        Index("ix_share_links_execution_id", "execution_id"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    execution_id: Mapped[str] = mapped_column(Text, ForeignKey("executions.id"))
    role: Mapped[str] = mapped_column(Text)
    label: Mapped[str | None] = mapped_column(Text)
    token_hash: Mapped[str] = mapped_column(Text, unique=True)  # the token itself is never stored
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Participant(Base):
    """Someone who joined through a share link. The name is what they typed; nobody has checked it."""

    __tablename__ = "participants"
    __table_args__ = (
        CheckConstraint("role IN ('viewer', 'controller')", name="ck_participants_role"),
        Index("ix_participants_share_link_id", "share_link_id"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    share_link_id: Mapped[str] = mapped_column(Text, ForeignKey("share_links.id"))
    role: Mapped[str] = mapped_column(Text)  # copied from the link
    display_name: Mapped[str] = mapped_column(Text)
    secret_hash: Mapped[str] = mapped_column(Text, unique=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # their last sign of life
    # Set when their browser took a seat on another link: a browser has one seat at a time.
    left_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set while they are waiting for control. Like control itself, it only counts while their seat does.
    control_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ControlChange(Base):
    """One row for every time somebody got control of a run or gave it up. Written once, never changed."""

    __tablename__ = "control_changes"
    __table_args__ = (
        CheckConstraint(
            "reason IN ('joined', 'taken', 'handed_off', 'released')", name="ck_control_changes_reason"
        ),
        CheckConstraint(
            "(reason = 'released') = (controller_id IS NULL)", name="ck_control_changes_controller"
        ),
    )

    execution_id: Mapped[str] = mapped_column(Text, ForeignKey("run_controls.execution_id"), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str] = mapped_column(Text)
    controller_id: Mapped[str | None] = mapped_column(Text, ForeignKey("participants.id"))
    previous_controller_id: Mapped[str | None] = mapped_column(Text, ForeignKey("participants.id"))


class Intervention(Base):
    """The audit trail: one row for everything a person asked of a run. Rows are never deleted.

    Who, what, when and the states before and after are written once. Only the delivery fields
    (`status` and below) are filled in later, each from evidence: the SDK fetching the command, and
    the SDK's own control.* event for it.
    """

    __tablename__ = "interventions"
    __table_args__ = (
        UniqueConstraint("execution_id", "ordinal", name="uq_interventions_execution_id_ordinal"),
        UniqueConstraint(
            "participant_id", "client_request_id", name="uq_interventions_participant_id_client_request_id"
        ),
        CheckConstraint("action IN ('pause', 'resume', 'instruct')", name="ck_interventions_action"),
        CheckConstraint(
            "status IN ('sent', 'delivered', 'confirmed', 'cancelled', 'not_applied')",
            name="ck_interventions_status",
        ),
        CheckConstraint("(action = 'instruct') = (text IS NOT NULL)", name="ck_interventions_text"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    execution_id: Mapped[str] = mapped_column(Text, ForeignKey("run_controls.execution_id"))
    ordinal: Mapped[int] = mapped_column(Integer)
    participant_id: Mapped[str] = mapped_column(Text, ForeignKey("participants.id"))
    client_request_id: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    text: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    control_state_before: Mapped[str] = mapped_column(Text)
    control_state_after: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="sent", server_default="sent")
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmed_by_seq: Mapped[int | None] = mapped_column(Integer)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    read_by_seq: Mapped[int | None] = mapped_column(Integer)
