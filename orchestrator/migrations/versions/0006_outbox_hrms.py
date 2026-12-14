"""Outbox channel for HRMS writes (ONB-052, 054, 062).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-14 10:00:00

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_CHANNELS = (
    "email",
    "chat",
    "calendar",
    "chat_member",
    "chat_space",
    "sheet",
    "directory",
    "drive",
)
NEW_CHANNELS = (*OLD_CHANNELS, "hrms")


def _in(values: tuple[str, ...]) -> str:
    return f"channel IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.drop_constraint(op.f("ck_outbox_outbox_channel"), "outbox", type_="check")
    op.create_check_constraint(op.f("ck_outbox_outbox_channel"), "outbox", _in(NEW_CHANNELS))


def downgrade() -> None:
    op.execute("DELETE FROM outbox WHERE channel = 'hrms'")
    op.drop_constraint(op.f("ck_outbox_outbox_channel"), "outbox", type_="check")
    op.create_check_constraint(op.f("ck_outbox_outbox_channel"), "outbox", _in(OLD_CHANNELS))
