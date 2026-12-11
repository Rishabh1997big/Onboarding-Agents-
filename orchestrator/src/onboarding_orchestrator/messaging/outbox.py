"""Writing to the outbox. Nothing is ever sent directly: a message becomes a row
with a unique idempotency key, and the dispatcher sends it later.

Adding the same key twice is a no-op, so the sweep can run any number of times.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..clients import TaskQueue
from ..db import Audience, Channel, Outbox, OutboxStatus
from ..joiners.service import audit


def enqueue(
    s: Session,
    *,
    key: str,
    channel: Channel,
    audience: Audience,
    recipient: str,
    payload: dict[str, Any],
    send_after: datetime,
    actor: str,
    joiner_id: int | None = None,
    task_instance_id: int | None = None,
    exempt: bool = False,
) -> Outbox | None:
    """Add a message; return the new row, or None if the key is already there.

    Key convention: ``j{joiner_id}|{task_code}|{kind}|{date}``, e.g.
    ``j42|ONB-010|reminder|2026-12-28``.
    """
    if send_after.tzinfo is None:
        raise ValueError("send_after must be timezone-aware")
    if audience == Audience.JOINER and joiner_id is None:
        raise ValueError("a message to a joiner needs joiner_id")
    if not recipient.strip():
        raise ValueError("recipient is empty")
    new_id = s.execute(
        insert(Outbox)
        .values(
            idempotency_key=key,
            joiner_id=joiner_id,
            task_instance_id=task_instance_id,
            channel=channel.value,
            audience=audience.value,
            recipient=recipient.strip(),
            payload=payload,
            send_after=send_after,
            exempt=exempt,
        )
        .on_conflict_do_nothing(index_elements=["idempotency_key"])
        .returning(Outbox.id)
    ).scalar_one_or_none()
    if new_id is None:
        return None
    audit(s, actor, "outbox", new_id, "queued", {"key": key, "send_after": send_after.isoformat()})
    return s.get(Outbox, new_id)


def task_name(outbox_id: int, at: datetime) -> str:
    """One Cloud Task per row and send time; scheduling it again is rejected."""
    return f"ob-{outbox_id}-{int(at.timestamp())}"


def dispatch_path(outbox_id: int) -> str:
    return f"/tasks/dispatch/{outbox_id}"


def schedule(queue: TaskQueue, row: Outbox) -> str:
    """Ask Cloud Tasks to dispatch `row` at its send_after. Call after the row is
    committed, so the task can never run before the row exists."""
    name = task_name(row.id, row.send_after)
    queue.schedule(name, dispatch_path(row.id), row.send_after)
    row.cloud_task_name = name
    return name


def due_pending(s: Session, now: datetime, limit: int = 200) -> list[Outbox]:
    """Rows that should have gone by now (lost or never-created Cloud Task).
    The sweep re-schedules them as a safety net."""
    return list(
        s.scalars(
            select(Outbox)
            .where(Outbox.status == OutboxStatus.PENDING, Outbox.send_after <= now)
            .order_by(Outbox.send_after)
            .limit(limit)
        )
    )
