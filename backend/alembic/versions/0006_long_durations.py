"""Room for durations above 24.8 days, and for the tokens of a run that add up to more than one step may have.

An agent whose clock was set during the run, from 1970 for example, has such a duration. It could not be stored,
so its run could never end, not even by a timeout.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

COLUMNS = {
    "executions": ("duration_ms", "tokens_input", "tokens_output"),
    "steps": ("duration_ms",),
    "run_controls": ("paused_ms",),
}


def upgrade() -> None:
    for table, columns in COLUMNS.items():
        for column in columns:
            op.alter_column(table, column, type_=sa.BigInteger, existing_type=sa.Integer)


def downgrade() -> None:
    """Fails if a value needs the room: it is not ours to change."""
    for table, columns in COLUMNS.items():
        for column in columns:
            op.alter_column(table, column, type_=sa.Integer, existing_type=sa.BigInteger)
