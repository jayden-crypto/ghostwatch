"""Run control: share links, participants, interventions and the control state of a run.

Additive: no table or column of 0001 changes, and an execution without a run_controls row behaves as before.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-23
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TIMESTAMPTZ = sa.DateTime(timezone=True)
CONTROL_STATES = "('running', 'pause_requested', 'paused', 'resume_requested', 'pause_expired')"


def upgrade() -> None:
    op.create_table(
        "run_controls",
        sa.Column("execution_id", sa.Text, sa.ForeignKey("executions.id"), primary_key=True),
        sa.Column("state", sa.Text, nullable=False, server_default=sa.text("'running'")),
        sa.Column("paused_ms", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("held_since", TIMESTAMPTZ),
        sa.Column("sdk_last_poll_at", TIMESTAMPTZ),
        sa.CheckConstraint(f"state IN {CONTROL_STATES}", name="ck_run_controls_state"),
    )

    op.create_table(
        "share_links",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("execution_id", sa.Text, sa.ForeignKey("executions.id"), nullable=False),
        sa.Column("role", sa.Text, nullable=False),
        sa.Column("label", sa.Text),
        sa.Column("token_hash", sa.Text, nullable=False, unique=True),
        sa.Column("created_at", TIMESTAMPTZ, nullable=False),
        sa.Column("expires_at", TIMESTAMPTZ, nullable=False),
        sa.Column("revoked_at", TIMESTAMPTZ),
        sa.CheckConstraint("role IN ('viewer', 'controller')", name="ck_share_links_role"),
    )
    op.create_index("ix_share_links_execution_id", "share_links", ["execution_id"])
    op.create_index(
        "uq_share_links_one_controller",
        "share_links",
        ["execution_id"],
        unique=True,
        postgresql_where=sa.text("role = 'controller' AND revoked_at IS NULL"),
    )

    op.create_table(
        "participants",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("share_link_id", sa.Text, sa.ForeignKey("share_links.id"), nullable=False),
        sa.Column("role", sa.Text, nullable=False),
        sa.Column("display_name", sa.Text, nullable=False),
        sa.Column("secret_hash", sa.Text, nullable=False, unique=True),
        sa.Column("joined_at", TIMESTAMPTZ, nullable=False),
        sa.CheckConstraint("role IN ('viewer', 'controller')", name="ck_participants_role"),
    )
    op.create_index("ix_participants_share_link_id", "participants", ["share_link_id"])
    op.create_index(
        "uq_participants_one_controller",
        "participants",
        ["share_link_id"],
        unique=True,
        postgresql_where=sa.text("role = 'controller'"),
    )

    op.create_table(
        "interventions",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("execution_id", sa.Text, sa.ForeignKey("run_controls.execution_id"), nullable=False),
        sa.Column("ordinal", sa.Integer, nullable=False),
        sa.Column("participant_id", sa.Text, sa.ForeignKey("participants.id"), nullable=False),
        sa.Column("client_request_id", sa.Text, nullable=False),
        sa.Column("action", sa.Text, nullable=False),
        sa.Column("text", sa.Text),
        sa.Column("created_at", TIMESTAMPTZ, nullable=False),
        sa.Column("control_state_before", sa.Text, nullable=False),
        sa.Column("control_state_after", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False, server_default=sa.text("'sent'")),
        sa.Column("delivered_at", TIMESTAMPTZ),
        sa.Column("confirmed_at", TIMESTAMPTZ),
        sa.Column("confirmed_by_seq", sa.Integer),
        sa.Column("read_at", TIMESTAMPTZ),
        sa.Column("read_by_seq", sa.Integer),
        sa.UniqueConstraint("execution_id", "ordinal", name="uq_interventions_execution_id_ordinal"),
        sa.UniqueConstraint(
            "participant_id", "client_request_id", name="uq_interventions_participant_id_client_request_id"
        ),
        sa.CheckConstraint("action IN ('pause', 'resume', 'instruct')", name="ck_interventions_action"),
        sa.CheckConstraint(
            "status IN ('sent', 'delivered', 'confirmed', 'cancelled', 'not_applied')",
            name="ck_interventions_status",
        ),
        sa.CheckConstraint("(action = 'instruct') = (text IS NOT NULL)", name="ck_interventions_text"),
    )


def downgrade() -> None:
    op.drop_table("interventions")
    op.drop_table("participants")
    op.drop_table("share_links")
    op.drop_table("run_controls")
