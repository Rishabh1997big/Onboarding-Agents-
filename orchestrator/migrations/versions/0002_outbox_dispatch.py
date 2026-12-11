"""Outbox for the dispatcher: audience column, checked status and channel, cap index.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-11 15:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUSES = ("pending", "sending", "sent", "shadowed", "skipped", "cancelled", "failed")
CHANNELS = ("email", "chat", "calendar")
AUDIENCES = ("joiner", "staff")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    # No outbox rows exist before this step; the default only covers that case.
    op.add_column(
        "outbox",
        sa.Column("audience", sa.String(32), server_default="staff", nullable=False),
    )
    op.alter_column("outbox", "audience", server_default=None)
    op.alter_column("outbox", "channel", type_=sa.String(32), existing_nullable=False)
    op.alter_column(
        "outbox",
        "status",
        type_=sa.String(32),
        existing_nullable=False,
        existing_server_default="pending",
    )
    op.create_check_constraint(op.f("ck_outbox_outbox_status"), "outbox", _in("status", STATUSES))
    op.create_check_constraint(op.f("ck_outbox_outbox_channel"), "outbox", _in("channel", CHANNELS))
    op.create_check_constraint(
        op.f("ck_outbox_outbox_audience"), "outbox", _in("audience", AUDIENCES)
    )
    op.create_index("ix_outbox_joiner_sent", "outbox", ["joiner_id", "sent_at"])


def downgrade() -> None:
    op.drop_index("ix_outbox_joiner_sent", table_name="outbox")
    for name in ("audience", "channel", "status"):
        op.drop_constraint(op.f(f"ck_outbox_outbox_{name}"), "outbox", type_="check")
    op.alter_column(
        "outbox",
        "status",
        type_=sa.Text(),
        existing_nullable=False,
        existing_server_default="pending",
    )
    op.alter_column("outbox", "channel", type_=sa.Text(), existing_nullable=False)
    op.drop_column("outbox", "audience")
