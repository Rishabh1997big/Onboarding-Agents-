"""Joiners added late: the day the agent took each joiner on.

Steps due before ``tracked_from`` are left to HR: the agent neither runs nor chases
them, and Pratishtha gets one list of them. Existing joiners keep NULL (the whole
plan counts, as before).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-17 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("joiners", sa.Column("tracked_from", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("joiners", "tracked_from")
