"""What a tool's check saw after the call (`outcome.checked`), compared with what the tool reported.

A column of its own and not a part of `metadata`, because an agent can write anything into that.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-30
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("steps", sa.Column("outcome", postgresql.JSONB(none_as_null=True), nullable=True))


def downgrade() -> None:
    op.drop_column("steps", "outcome")
