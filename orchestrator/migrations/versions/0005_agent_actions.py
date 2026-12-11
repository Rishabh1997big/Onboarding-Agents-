"""Agent actions: joiner details, staff phone, task data, outbox channels for Google writes.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-12 10:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_CHANNELS = ("email", "chat", "calendar")
NEW_CHANNELS = (*OLD_CHANNELS, "chat_member", "chat_space", "sheet", "directory", "drive")


def _in(values: tuple[str, ...]) -> str:
    return f"channel IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.add_column("joiners", sa.Column("delivery_address", sa.Text(), nullable=True))
    op.add_column("joiners", sa.Column("birth_date", sa.Date(), nullable=True))
    op.add_column("joiners", sa.Column("chat_user_id", sa.Text(), nullable=True))
    op.create_unique_constraint(op.f("uq_joiners_chat_user_id"), "joiners", ["chat_user_id"])
    op.add_column("people", sa.Column("phone", sa.Text(), nullable=True))
    op.add_column(
        "task_instances",
        sa.Column(
            "data",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
    )
    op.drop_constraint(op.f("ck_outbox_outbox_channel"), "outbox", type_="check")
    op.create_check_constraint(op.f("ck_outbox_outbox_channel"), "outbox", _in(NEW_CHANNELS))


def downgrade() -> None:
    op.drop_constraint(op.f("ck_outbox_outbox_channel"), "outbox", type_="check")
    op.create_check_constraint(op.f("ck_outbox_outbox_channel"), "outbox", _in(OLD_CHANNELS))
    op.drop_column("task_instances", "data")
    op.drop_column("people", "phone")
    op.drop_constraint(op.f("uq_joiners_chat_user_id"), "joiners", type_="unique")
    op.drop_column("joiners", "chat_user_id")
    op.drop_column("joiners", "birth_date")
    op.drop_column("joiners", "delivery_address")
