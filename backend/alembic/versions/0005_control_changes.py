"""Control that changes hands: who has it, who asks for it, and a record of every change.

A run can now have several controller links and a link several people, so the indexes that allowed only
one of each go. Until now, whoever joined with a controller link got control by it. That is what this
writes down for the runs that exist already.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

TIMESTAMPTZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.drop_index("uq_share_links_one_controller", table_name="share_links")
    op.drop_index("uq_participants_one_controller", table_name="participants")
    op.add_column("run_controls", sa.Column("controller_id", sa.Text, sa.ForeignKey("participants.id")))
    op.add_column("participants", sa.Column("control_requested_at", TIMESTAMPTZ))
    op.create_table(
        "control_changes",
        sa.Column("execution_id", sa.Text, sa.ForeignKey("run_controls.execution_id"), primary_key=True),
        sa.Column("ordinal", sa.Integer, primary_key=True),
        sa.Column("changed_at", TIMESTAMPTZ, nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("controller_id", sa.Text, sa.ForeignKey("participants.id")),
        sa.Column("previous_controller_id", sa.Text, sa.ForeignKey("participants.id")),
        sa.CheckConstraint(
            "reason IN ('joined', 'taken', 'handed_off', 'released')", name="ck_control_changes_reason"
        ),
        sa.CheckConstraint(
            "(reason = 'released') = (controller_id IS NULL)", name="ck_control_changes_controller"
        ),
    )
    # The one before had always lost control by then: a new controller link needed the old one to have ended.
    op.execute(
        """
        INSERT INTO control_changes (execution_id, ordinal, changed_at, reason, controller_id)
        SELECT link.execution_id,
               row_number() OVER (PARTITION BY link.execution_id ORDER BY person.joined_at, person.id),
               person.joined_at, 'joined', person.id
        FROM participants person JOIN share_links link ON link.id = person.share_link_id
        WHERE person.role = 'controller'
        """
    )
    # The live hint used to count these seats and every ended controller link itself. Now it only counts the
    # seats that ended, so the revision takes over the rest: what a page is told must never go down.
    op.execute(
        """
        UPDATE run_controls control
        SET controller_id = latest.controller_id, revision = control.revision + latest.ordinal
        FROM (
            SELECT DISTINCT ON (execution_id) execution_id, ordinal, controller_id
            FROM control_changes ORDER BY execution_id, ordinal DESC
        ) latest
        WHERE latest.execution_id = control.execution_id
        """
    )
    op.execute(
        """
        UPDATE run_controls control
        SET revision = control.revision + unused.links
        FROM (
            SELECT link.execution_id, count(*) AS links
            FROM share_links link LEFT JOIN participants person ON person.share_link_id = link.id
            WHERE link.role = 'controller' AND person.id IS NULL
              AND (link.revoked_at IS NOT NULL OR link.expires_at <= now())
            GROUP BY link.execution_id
        ) unused
        WHERE unused.execution_id = control.execution_id
        """
    )


def downgrade() -> None:
    """Fails, and changes nothing, if a run has several controllers by now: the old rules can't hold them."""
    op.create_index(
        "uq_share_links_one_controller",
        "share_links",
        ["execution_id"],
        unique=True,
        postgresql_where=sa.text("role = 'controller' AND revoked_at IS NULL"),
    )
    op.create_index(
        "uq_participants_one_controller",
        "participants",
        ["share_link_id"],
        unique=True,
        postgresql_where=sa.text("role = 'controller'"),
    )
    op.drop_table("control_changes")
    op.drop_column("participants", "control_requested_at")
    op.drop_column("run_controls", "controller_id")
