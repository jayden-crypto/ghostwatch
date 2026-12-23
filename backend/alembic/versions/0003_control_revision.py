"""Run control: a revision that moves with every change, and what a paused agent is held before.

Additive: two columns on run_controls, which only controllable runs have.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-24
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "run_controls", sa.Column("revision", sa.Integer, nullable=False, server_default=sa.text("0"))
    )
    op.add_column("run_controls", sa.Column("held_before", postgresql.JSONB))


def downgrade() -> None:
    op.drop_column("run_controls", "held_before")
    op.drop_column("run_controls", "revision")
