"""Send one outbox row, after every safety check (docs/ARCHITECTURE.md, flow D).

Cloud Tasks calls ``POST /tasks/dispatch/{id}`` at the row's send time. Order:

1. Already finished?            -> nothing to do (safe to run twice).
2. Left in ``sending``?          -> a run died mid-send: mark ``failed`` for HR,
                                    never resend blindly ("never send twice").
3. ONBOARDING_ENABLED off?       -> leave it pending; the sweep picks it up later.
4. Joiner no longer active?      -> ``cancelled``.
5. Called before send_after?     -> re-schedule for send_after.
5b. Joining day, welcome not out? -> a message to the joiner waits until the
                                    welcome (ONB-016) has gone, so it always comes
                                    first (decided 2026-12-15). Timed rows (``exempt``)
                                    don't wait; after LATE_LIMIT the welcome counts
                                    as missed and nothing waits any more.
6. To the joiner (RULE-01)?      -> quiet hours / daily cap: re-schedule for the
                                    next allowed time. A per-joiner lock makes the
                                    count safe when two rows go at once. Rows marked
                                    ``exempt`` (fixed-time day-one steps, session
                                    reminders) skip this only while fixed_time_exempt
                                    is on. Calendar invites never count toward the cap
                                    and are never held by it (HR, 2026-12-15).
7. ONBOARDING_SEND_ENABLED off?  -> ``shadowed``: logged, not sent.
8. Joiner not in the pilot?      -> ``skipped``.
9. Mark ``sending`` and COMMIT, then send, then mark ``sent``.
   SendError (the provider said no) -> back to pending; the route answers 503 so
   Cloud Tasks retries, until dispatch_max_attempts -> ``failed``. A permanent
   SendError (bad address, Chat app not added) -> ``failed`` at once. Any other
   error means we can't tell whether it went -> ``failed`` straight away.

Every ``failed`` row also queues a short alert to HR (ALERT_ROLE) through the
outbox, so somebody looks at it. An alert that fails itself only logs: no alert
about an alert.

In shadow mode shadowed rows count toward the daily cap, so shadow runs show the
same timing the real ones will.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..catalog import get_catalog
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
from .actions import LATE_LIMIT
from .outbox import enqueue, schedule
from .policy import IST, Rules, check_joiner_message, day_window
from .recipients import recipients

log = logging.getLogger(__name__)
ACTOR = "dispatcher"
ALERT_ROLE = "pratishtha"  # HR operations: hears about every message that failed
ALERT_KIND = "send_failed"
WELCOME = "ONB-016"  # on the joining day, the joiner's first message
WELCOME_RECHECK = timedelta(minutes=5)


@dataclass(frozen=True)
class _Run:
    """What _close needs to queue the HR alert."""

    settings: Settings
    queue: TaskQueue
    now: datetime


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
    run = _Run(settings, queue, now)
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
            run,
        )
    if not settings.enabled:
        s.rollback()
        return Result("disabled")

    joiner = s.get(Joiner, row.joiner_id) if row.joiner_id is not None else None
    if joiner is not None and joiner.status != JoinerStatus.ACTIVE:
        return _close(
            s, row, OutboxStatus.CANCELLED, "cancelled", f"joiner is {joiner.status}", run
        )

    if row.send_after > now:
        name = schedule(queue, row)
        s.commit()
        return Result("early", detail=name)

    wait = _wait_for_welcome(s, row, joiner, now)
    if wait is not None:
        row.send_after = wait
        schedule(queue, row)
        audit(
            s,
            ACTOR,
            "outbox",
            row.id,
            "deferred",
            {"reason": "before_welcome", "until": wait.isoformat()},
        )
        s.commit()
        return Result("deferred", detail="before_welcome")

    if (
        row.audience == Audience.JOINER
        and row.channel != Channel.CALENDAR
        and not (row.exempt and settings.fixed_time_exempt)
    ):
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
        return _close(s, row, OutboxStatus.SKIPPED, "skipped", "joiner is not in the pilot", run)

    return _send(s, row, run, sender=sender)


def _send(s: Session, row: Outbox, run: _Run, *, sender: Sender) -> Result:
    now = run.now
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
            return _close(s, row, OutboxStatus.FAILED, "failed", f"permanent: {e}"[:500], run)
        return _after_error(s, row.id, run, f"{e}", definite=True)
    except Exception as e:  # noqa: BLE001 - unknown outcome; recorded, never re-sent
        log.exception("unclear send outcome for outbox %s", row.id)
        return _after_error(s, row.id, run, f"{type(e).__name__}: {e}", definite=False)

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


def _after_error(s: Session, outbox_id: int, run: _Run, error: str, *, definite: bool) -> Result:
    row = s.get(Outbox, outbox_id, with_for_update=True, populate_existing=True)
    error = error[:500]
    if not definite:
        return _close(
            s, row, OutboxStatus.FAILED, "failed", f"unclear whether it was sent: {error}", run
        )
    if row.attempts >= run.settings.max_attempts:
        return _close(
            s,
            row,
            OutboxStatus.FAILED,
            "failed",
            f"gave up after {row.attempts} attempts: {error}",
            run,
        )
    row.status = OutboxStatus.PENDING
    row.sent_at = None
    row.last_error = error
    audit(s, ACTOR, "outbox", row.id, "send_error", {"attempt": row.attempts, "error": error})
    s.commit()
    return Result("retry", retry=True, detail=error)


def _close(
    s: Session, row: Outbox, status: OutboxStatus, outcome: str, reason: str, run: _Run
) -> Result:
    row.status = status
    row.last_error = reason
    audit(s, ACTOR, "outbox", row.id, outcome, {"reason": reason})
    alerts: list[Outbox] = []
    if status == OutboxStatus.FAILED:
        log.error("outbox %s failed: %s", row.id, reason)
        alerts = _alert_hr(s, row, reason, run)
    s.commit()
    for a in alerts:  # committed first, so the task can never run before the row
        schedule(run.queue, a)
    if alerts:
        s.commit()
    return Result(outcome, detail=reason)


def _alert_hr(s: Session, row: Outbox, reason: str, run: _Run) -> list[Outbox]:
    """Queue one alert per HR recipient about a failed row. Once per row (the key),
    never for a failed alert, and not tied to the joiner, so pilot and withdrawal
    checks do not hold it back."""
    if row.payload.get("kind") == ALERT_KIND:
        log.error("alert outbox %s failed too; not alerting again", row.id)
        return []
    targets = recipients(s, None, ALERT_ROLE, run.now.astimezone(IST).date(), run.settings)
    if not targets:
        log.error("nobody set up as %s to hear about failed outbox %s", ALERT_ROLE, row.id)
        return []
    subject, body = alert_text(s, row, reason)
    out = []
    for rc in dict.fromkeys(targets):
        a = enqueue(
            s,
            key=f"alert|{ALERT_KIND}|{row.id}|{rc.address.lower()}",
            channel=rc.channel,
            audience=Audience.STAFF,
            recipient=rc.address,
            payload={"subject": subject, "body": body, "kind": ALERT_KIND, "outbox_id": row.id},
            send_after=run.now,
            actor=ACTOR,
        )
        if a is not None:
            out.append(a)
    return out


def alert_text(s: Session, row: Outbox, reason: str) -> tuple[str, str]:
    joiner = s.get(Joiner, row.joiner_id) if row.joiner_id is not None else None
    task = row.payload.get("task")
    what = " ".join(x for x in (task, row.payload.get("subject")) if x) or row.channel.value
    about = f" for {joiner.name}" if joiner is not None else ""
    lines = [
        f"A message{about} could not be sent and will not be retried.",
        "",
        f"What: {what}",
        f"To: {row.recipient} ({row.channel.value})",
        f"Why: {reason}",
        f"Outbox row: {row.id}",
        "",
        "Please check whether it reached them and send it by hand if needed.",
    ]
    return f"Not sent: {task or row.channel.value}{about}", "\n".join(lines)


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


def _wait_for_welcome(s: Session, row: Outbox, joiner: Joiner | None, now: datetime):
    """On the joining day, when a joiner message must wait for the welcome; else None."""
    if joiner is None or row.audience != Audience.JOINER or row.exempt:
        return None
    prefix = f"j{joiner.id}|{WELCOME}|"
    if row.idempotency_key.startswith(prefix) or now.astimezone(IST).date() != joiner.doj:
        return None
    try:
        at = get_catalog().get(WELCOME).timing.time
    except KeyError:
        return None
    if at is None:
        return None
    welcome_at = datetime.combine(joiner.doj, time.fromisoformat(at), IST)
    if now >= welcome_at + LATE_LIMIT:
        return None  # the welcome was missed: stop holding the rest
    statuses = s.scalars(
        select(Outbox.status).where(
            Outbox.joiner_id == joiner.id,
            Outbox.audience == Audience.JOINER,
            Outbox.idempotency_key.startswith(prefix),
        )
    ).all()
    if statuses and all(st in OUTBOX_DONE for st in statuses):
        return None
    return max(now, welcome_at) + WELCOME_RECHECK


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
                Outbox.channel != Channel.CALENDAR,  # invites don't count (HR, 2026-12-15)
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
