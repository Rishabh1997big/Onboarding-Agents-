"""Send one outbox row, after every safety check (docs/ARCHITECTURE.md, flow D).

Cloud Tasks calls ``POST /tasks/dispatch/{id}`` at the row's send time. Order:

1. Already finished?            -> nothing to do (safe to run twice).
2. Left in ``sending``?          -> a run died mid-send: mark ``failed`` for HR,
                                    never resend blindly ("never send twice").
3. ONBOARDING_ENABLED off?       -> leave it pending; the sweep picks it up later.
4. Joiner no longer active?      -> ``cancelled``.
5. Called before send_after?     -> re-schedule for send_after.
6. To the joiner (RULE-01)?      -> quiet hours / daily cap: re-schedule for the
                                    next allowed time. A per-joiner lock makes the
                                    count safe when two rows go at once. Rows marked
                                    ``exempt`` (fixed-time day-one steps) skip this
                                    only while FIXED_TIME_EXEMPT is on.
7. ONBOARDING_SEND_ENABLED off?  -> ``shadowed``: logged, not sent.
8. Joiner not in the pilot?      -> ``skipped``.
9. Mark ``sending`` and COMMIT, then send, then mark ``sent``.
   SendError (the provider said no) -> back to pending; the route answers 503 so
   Cloud Tasks retries, until DISPATCH_MAX_ATTEMPTS -> ``failed``. A permanent
   SendError (bad address, Chat app not added) -> ``failed`` at once. Any other
   error means we can't tell whether it went -> ``failed`` straight away.

In shadow mode shadowed rows count toward the daily cap, so shadow runs show the
same timing the real ones will.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..clients import Message, Sender, SendError, TaskQueue
from ..db import (
    OUTBOX_DONE,
    Approval,
    Audience,
    Channel,
    Joiner,
    JoinerStatus,
    MessageLog,
    Outbox,
    OutboxStatus,
)
from ..joiners.service import audit
from ..settings import Settings
from .outbox import schedule
from .policy import Rules, check_joiner_message, day_window

log = logging.getLogger(__name__)
ACTOR = "dispatcher"


@dataclass(frozen=True)
class Result:
    outcome: str
    retry: bool = False  # True: the route answers 503 so Cloud Tasks tries again
    detail: str = ""


def get_now() -> datetime:
    """FastAPI dependency, so tests can fix the clock."""
    return datetime.now(UTC)


def dispatch(
    s: Session,
    outbox_id: int,
    *,
    settings: Settings,
    sender: Sender,
    queue: TaskQueue,
    now: datetime,
) -> Result:
    row = s.get(Outbox, outbox_id, with_for_update=True, populate_existing=True)
    if row is None:
        return Result("missing")
    if row.status in OUTBOX_DONE:
        s.rollback()
        return Result("done", detail=row.status.value)
    if row.status == OutboxStatus.SENDING:
        return _close(
            s,
            row,
            OutboxStatus.FAILED,
            "interrupted",
            "a previous run stopped while sending; check whether it arrived before resending",
        )
    if not settings.enabled:
        s.rollback()
        return Result("disabled")

    joiner = s.get(Joiner, row.joiner_id) if row.joiner_id is not None else None
    if joiner is not None and joiner.status != JoinerStatus.ACTIVE:
        return _close(s, row, OutboxStatus.CANCELLED, "cancelled", f"joiner is {joiner.status}")

    if row.send_after > now:
        name = schedule(queue, row)
        s.commit()
        return Result("early", detail=name)

    if row.audience == Audience.JOINER and not (row.exempt and settings.fixed_time_exempt):
        s.execute(select(func.pg_advisory_xact_lock(row.joiner_id)))
        shadow = not settings.send_enabled
        rules = Rules(settings.quiet_start, settings.quiet_end, settings.joiner_max_per_day)
        verdict = check_joiner_message(now, _sent_today(s, row.joiner_id, now, shadow), rules)
        if not verdict.send_now:
            row.send_after = verdict.not_before
            name = schedule(queue, row)
            audit(
                s,
                ACTOR,
                "outbox",
                row.id,
                "deferred",
                {
                    "reason": verdict.reason,
                    "until": verdict.not_before.isoformat(),
                },
            )
            s.commit()
            return Result("deferred", detail=verdict.reason)

    if not settings.send_enabled:
        row.status = OutboxStatus.SHADOWED
        row.sent_at = now
        _log_message(s, row, now, shadow=True)
        audit(s, ACTOR, "outbox", row.id, "shadowed", {"recipient": row.recipient})
        s.commit()
        return Result("shadowed")

    if joiner is not None and not in_pilot(joiner, settings):
        return _close(s, row, OutboxStatus.SKIPPED, "skipped", "joiner is not in the pilot")

    return _send(s, row, settings=settings, sender=sender, now=now)


def _send(s: Session, row: Outbox, *, settings: Settings, sender: Sender, now: datetime) -> Result:
    row.status = OutboxStatus.SENDING
    row.attempts += 1
    row.sent_at = now
    s.commit()  # from here on a crash leaves 'sending', which step 2 catches

    message = Message(row.channel.value, row.recipient, row.payload, row.idempotency_key)
    try:
        provider_id = sender.send(message)
    except SendError as e:
        if e.permanent:
            row = s.get(Outbox, row.id, with_for_update=True, populate_existing=True)
            return _close(s, row, OutboxStatus.FAILED, "failed", f"permanent: {e}"[:500])
        return _after_error(s, row.id, settings, f"{e}", definite=True)
    except Exception as e:  # noqa: BLE001 - unknown outcome; recorded, never re-sent
        log.exception("unclear send outcome for outbox %s", row.id)
        return _after_error(s, row.id, settings, f"{type(e).__name__}: {e}", definite=False)

    row = s.get(Outbox, row.id, with_for_update=True, populate_existing=True)
    row.status = OutboxStatus.SENT
    row.last_error = None
    if row.channel == Channel.CHAT and row.payload.get("cards") and provider_id:
        _remember_card(s, row.payload.get("approval_id"), provider_id)
    if row.channel == Channel.DIRECTORY and provider_id:
        _remember_chat_user(s, row.joiner_id, provider_id)
    _log_message(s, row, now, shadow=False)
    audit(s, ACTOR, "outbox", row.id, "sent", {"provider_id": provider_id})
    s.commit()
    return Result("sent", detail=provider_id or "")


def _after_error(
    s: Session, outbox_id: int, settings: Settings, error: str, *, definite: bool
) -> Result:
    row = s.get(Outbox, outbox_id, with_for_update=True, populate_existing=True)
    error = error[:500]
    if not definite:
        return _close(
            s, row, OutboxStatus.FAILED, "failed", f"unclear whether it was sent: {error}"
        )
    if row.attempts >= settings.max_attempts:
        return _close(
            s, row, OutboxStatus.FAILED, "failed", f"gave up after {row.attempts} attempts: {error}"
        )
    row.status = OutboxStatus.PENDING
    row.sent_at = None
    row.last_error = error
    audit(s, ACTOR, "outbox", row.id, "send_error", {"attempt": row.attempts, "error": error})
    s.commit()
    return Result("retry", retry=True, detail=error)


def _close(s: Session, row: Outbox, status: OutboxStatus, outcome: str, reason: str) -> Result:
    row.status = status
    row.last_error = reason
    audit(s, ACTOR, "outbox", row.id, outcome, {"reason": reason})
    if status == OutboxStatus.FAILED:
        # TODO(step 4): also tell HR in Chat once the real sender exists.
        log.error("outbox %s failed: %s", row.id, reason)
    s.commit()
    return Result(outcome, detail=reason)


def _remember_card(s: Session, approval_id: int | None, message_name: str) -> None:
    """Keep the Chat message of an approval card, so it can be edited later."""
    a = s.get(Approval, approval_id) if approval_id else None
    if a is not None and a.card_message_id is None:
        a.card_message_id = message_name


def _remember_chat_user(s: Session, joiner_id: int | None, user_id: str) -> None:
    """The Directory id is the joiner's Chat id: from now on they get Chat (from DOJ)."""
    j = s.get(Joiner, joiner_id) if joiner_id else None
    if j is not None and j.chat_user_id is None and user_id.isdigit():
        j.chat_user_id = f"users/{user_id}"


def _sent_today(s: Session, joiner_id: int, now: datetime, shadow: bool) -> int:
    start, end = day_window(now)
    counted = [OutboxStatus.SENT, OutboxStatus.SENDING]
    if shadow:
        counted.append(OutboxStatus.SHADOWED)
    return (
        s.scalar(
            select(func.count())
            .select_from(Outbox)
            .where(
                Outbox.joiner_id == joiner_id,
                Outbox.audience == Audience.JOINER,
                Outbox.status.in_(counted),
                Outbox.sent_at >= start,
                Outbox.sent_at < end,
            )
        )
        or 0
    )


def _log_message(s: Session, row: Outbox, now: datetime, *, shadow: bool) -> None:
    s.add(
        MessageLog(
            outbox_id=row.id,
            joiner_id=row.joiner_id,
            channel=row.channel.value,
            recipient=row.recipient,
            sent_at=now,
            shadow=shadow,
        )
    )


def in_pilot(joiner: Joiner, settings: Settings) -> bool:
    """A joiner gets real messages if marked pilot, or listed by email, or the list is '*'."""
    allow = settings.pilot_allowlist
    if joiner.pilot or "*" in allow:
        return True
    emails = {e.lower() for e in (joiner.personal_email, joiner.work_email) if e}
    return bool(emails & set(allow))
