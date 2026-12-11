"""Task answers and session times, for the reminder planner.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-11 18:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = ("outcome", "outcome_at", "session_at")


def upgrade() -> None:
    op.add_column("task_instances", sa.Column("outcome", sa.Text(), nullable=True))
    op.add_column(
        "task_instances", sa.Column("outcome_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "task_instances", sa.Column("session_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    for name in reversed(COLUMNS):
        op.drop_column("task_instances", name)
