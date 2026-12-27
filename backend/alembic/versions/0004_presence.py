"""Presence: when a participant was last heard from, and whether they gave up their seat.

Additive: two columns on participants, which only share links have.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-27
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

TIMESTAMPTZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column("participants", sa.Column("last_seen_at", TIMESTAMPTZ))
    op.execute("UPDATE participants SET last_seen_at = joined_at")  # the last thing known about them
    op.alter_column("participants", "last_seen_at", nullable=False)
    op.add_column("participants", sa.Column("left_at", TIMESTAMPTZ))


def downgrade() -> None:
    op.drop_column("participants", "left_at")
    op.drop_column("participants", "last_seen_at")
