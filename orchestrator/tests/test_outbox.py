"""Outbox and dispatcher on the rolled-back test database (flow D)."""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from onboarding_orchestrator.clients import (
    SendError,
    StubSender,
    StubTaskQueue,
    get_sender,
    get_task_queue,
)
from onboarding_orchestrator.db import (
    Audience,
    AuditLog,
    Channel,
    JoinerStatus,
    MessageLog,
    Outbox,
    OutboxStatus,
    get_db,
)
from onboarding_orchestrator.joiners import service
from onboarding_orchestrator.main import app
from onboarding_orchestrator.messaging import outbox
from onboarding_orchestrator.messaging.dispatcher import dispatch, get_now
from onboarding_orchestrator.messaging.policy import IST
from onboarding_orchestrator.settings import Settings, get_settings

from .test_db import example

LIVE = Settings(enabled=True, send_enabled=True, pilot_allowlist=("*",))
SHADOW = Settings(enabled=True, send_enabled=False)
JOINER_EMAIL = "example.joiner@gmail.com"


def at(h: int, m: int = 0, day: int = 14) -> datetime:
    return datetime(2026, 12, day, h, m, tzinfo=IST)


@pytest.fixture
def joiner(db, planner):
    return service.create_joiner(db, example(), planner, "test")


@pytest.fixture
def sender() -> StubSender:
    return StubSender()


@pytest.fixture
def queue() -> StubTaskQueue:
    return StubTaskQueue()


_n = 0


def add(
    db, joiner=None, *, audience=Audience.JOINER, send_after=None, key=None, channel=Channel.EMAIL
) -> Outbox:
    global _n
    _n += 1
    row = outbox.enqueue(
        db,
        key=key or f"test|{_n}",
        channel=channel,
        audience=audience,
        recipient=JOINER_EMAIL if audience == Audience.JOINER else "hr@bigsteptech.com",
        payload={"subject": "Hello", "body": "Welcome"},
        send_after=send_after or at(9, 0),
        actor="test",
        joiner_id=joiner.id if joiner else None,
    )
    db.commit()
    return row


def run(db, row, settings=LIVE, *, sender, queue, now=None):
    return dispatch(db, row.id, settings=settings, sender=sender, queue=queue, now=now or at(10))


def status(db, row) -> OutboxStatus:
    db.expire_all()
    return db.get(Outbox, row.id).status


def events(db, row) -> list[str]:
    q = select(AuditLog.event).where(AuditLog.entity == "outbox", AuditLog.entity_id == str(row.id))
    return list(db.scalars(q.order_by(AuditLog.id)))


# --- enqueue ----------------------------------------------------------------------


def test_same_key_twice_is_one_row(db, joiner):
    first = add(db, joiner, key="j|ONB-010|reminder|2026-12-28")
    assert first is not None
    again = outbox.enqueue(
        db,
        key="j|ONB-010|reminder|2026-12-28",
        channel=Channel.CHAT,
        audience=Audience.STAFF,
        recipient="x@y",
        payload={},
        send_after=at(9),
        actor="test",
    )
    assert again is None
    assert db.scalar(select(Outbox.id).where(Outbox.idempotency_key.like("j|ONB-010%"))) == first.id
    assert events(db, first) == ["queued"]


def test_joiner_message_needs_a_joiner(db):
    with pytest.raises(ValueError):
        outbox.enqueue(
            db,
            key="k",
            channel=Channel.EMAIL,
            audience=Audience.JOINER,
            recipient="a@b",
            payload={},
            send_after=at(9),
            actor="t",
        )


def test_naive_send_after_is_refused(db):
    with pytest.raises(ValueError):
        outbox.enqueue(
            db,
            key="k",
            channel=Channel.EMAIL,
            audience=Audience.STAFF,
            recipient="a@b",
            payload={},
            send_after=datetime(2026, 12, 14, 9),
            actor="t",
        )


def test_schedule_names_task_after_row_and_time(db, joiner, queue):
    row = add(db, joiner)
    name = outbox.schedule(queue, row)
    assert name == f"ob-{row.id}-{int(at(9).timestamp())}"
    assert queue.tasks[name] == (f"/tasks/dispatch/{row.id}", at(9))
    assert outbox.schedule(queue, row) == name and len(queue.tasks) == 1  # no duplicate task


def test_due_pending_finds_overdue_rows_only(db, joiner):
    late = add(db, joiner, send_after=at(9))
    add(db, joiner, send_after=at(18))
    assert [r.id for r in outbox.due_pending(db, at(10))] == [late.id]


# --- dispatch: the happy paths --------------------------------------------------------


def test_sends_once_and_logs(db, joiner, sender, queue):
    row = add(db, joiner)
    assert run(db, row, sender=sender, queue=queue).outcome == "sent"
    assert run(db, row, sender=sender, queue=queue).outcome == "done"  # safe to run twice
    assert len(sender.sent) == 1 and sender.sent[0].idempotency_key == row.idempotency_key
    db.expire_all()
    r = db.get(Outbox, row.id)
    assert (r.status, r.attempts, r.sent_at) == (OutboxStatus.SENT, 1, at(10))
    logs = db.scalars(select(MessageLog).where(MessageLog.outbox_id == row.id)).all()
    assert [(m.shadow, m.recipient) for m in logs] == [(False, "example.joiner@gmail.com")]
    assert events(db, row) == ["queued", "sent"]


def test_shadow_mode_logs_but_sends_nothing(db, joiner, sender, queue):
    row = add(db, joiner)
    assert run(db, row, SHADOW, sender=sender, queue=queue).outcome == "shadowed"
    assert sender.sent == [] and status(db, row) == OutboxStatus.SHADOWED
    assert db.scalar(select(MessageLog.shadow).where(MessageLog.outbox_id == row.id)) is True


def test_disabled_leaves_row_pending(db, joiner, sender, queue):
    row = add(db, joiner)
    assert run(db, row, Settings(), sender=sender, queue=queue).outcome == "disabled"
    assert status(db, row) == OutboxStatus.PENDING and sender.sent == []


def test_missing_row(db, sender, queue):
    r = dispatch(db, 999_999, settings=LIVE, sender=sender, queue=queue, now=at(10))
    assert r.outcome == "missing"


def test_early_call_reschedules(db, joiner, sender, queue):
    row = add(db, joiner, send_after=at(15))
    assert run(db, row, sender=sender, queue=queue, now=at(10)).outcome == "early"
    assert status(db, row) == OutboxStatus.PENDING and sender.sent == []
    assert [at_ for _, at_ in queue.tasks.values()] == [at(15)]


def test_withdrawn_joiner_is_cancelled(db, joiner, sender, queue):
    row = add(db, joiner)
    joiner.status = JoinerStatus.WITHDRAWN
    db.commit()
    assert run(db, row, sender=sender, queue=queue).outcome == "cancelled"
    assert status(db, row) == OutboxStatus.CANCELLED and sender.sent == []


# --- RULE-01: quiet hours and daily cap -------------------------------------------------


@pytest.mark.parametrize(
    ("now", "until"),
    [(at(20, 0), at(9, 0, day=15)), (at(8, 59), at(9, 0)), (at(23, 30), at(9, 0, day=15))],
)
def test_quiet_hours_defer_joiner_messages(db, joiner, sender, queue, now, until):
    row = add(db, joiner, send_after=at(0, 0))
    r = run(db, row, sender=sender, queue=queue, now=now)
    assert (r.outcome, r.detail) == ("deferred", "quiet_hours")
    db.expire_all()
    assert db.get(Outbox, row.id).send_after == until
    assert [a for _, a in queue.tasks.values()] == [until]
    assert sender.sent == []


def test_one_minute_before_quiet_hours_sends(db, joiner, sender, queue):
    row = add(db, joiner)
    assert run(db, row, sender=sender, queue=queue, now=at(19, 59)).outcome == "sent"


def test_staff_messages_ignore_quiet_hours(db, joiner, sender, queue):
    row = add(db, joiner, audience=Audience.STAFF, send_after=at(0))
    assert run(db, row, sender=sender, queue=queue, now=at(22)).outcome == "sent"


def test_fourth_joiner_message_waits_for_tomorrow(db, joiner, sender, queue):
    rows = [add(db, joiner) for _ in range(4)]
    outcomes = [run(db, r, sender=sender, queue=queue).outcome for r in rows]
    assert outcomes == ["sent", "sent", "sent", "deferred"]
    db.expire_all()
    assert db.get(Outbox, rows[3].id).send_after == at(9, 0, day=15)
    # Next morning it goes out.
    assert run(db, rows[3], sender=sender, queue=queue, now=at(9, 0, day=15)).outcome == "sent"


def test_staff_messages_do_not_use_the_joiner_cap(db, joiner, sender, queue):
    for _ in range(3):
        run(db, add(db, joiner), sender=sender, queue=queue)
    staff = add(db, joiner, audience=Audience.STAFF)
    assert run(db, staff, sender=sender, queue=queue).outcome == "sent"


def test_calendar_invites_do_not_use_the_joiner_cap(db, joiner, sender, queue):
    # HR (2026-12-15): invites don't count toward the 3 a day, and are never held by it.
    invite = add(db, joiner, channel=Channel.CALENDAR)
    assert run(db, invite, sender=sender, queue=queue).outcome == "sent"
    for _ in range(3):
        assert run(db, add(db, joiner), sender=sender, queue=queue).outcome == "sent"
    late_invite = add(db, joiner, channel=Channel.CALENDAR)
    assert run(db, late_invite, sender=sender, queue=queue).outcome == "sent"
    assert run(db, add(db, joiner), sender=sender, queue=queue).outcome == "deferred"


def test_cap_counts_shadowed_in_shadow_mode_only(db, joiner, sender, queue):
    for _ in range(3):
        assert run(db, add(db, joiner), SHADOW, sender=sender, queue=queue).outcome == "shadowed"
    fourth = add(db, joiner)
    assert run(db, fourth, SHADOW, sender=sender, queue=queue).outcome == "deferred"
    # Once sending is on, shadow rows no longer use up the real allowance.
    fifth = add(db, joiner)
    assert run(db, fifth, sender=sender, queue=queue).outcome == "sent"


# --- pilot allowlist ------------------------------------------------------------------


PILOT_ONLY = Settings(enabled=True, send_enabled=True, pilot_allowlist=("someone@else.com",))


def test_joiner_outside_pilot_is_skipped(db, joiner, sender, queue):
    row = add(db, joiner)
    assert run(db, row, PILOT_ONLY, sender=sender, queue=queue).outcome == "skipped"
    assert status(db, row) == OutboxStatus.SKIPPED and sender.sent == []


def test_staff_message_about_non_pilot_joiner_is_skipped(db, joiner, sender, queue):
    row = add(db, joiner, audience=Audience.STAFF)
    assert run(db, row, PILOT_ONLY, sender=sender, queue=queue).outcome == "skipped"


def test_message_without_joiner_ignores_pilot(db, sender, queue):
    row = add(db, None, audience=Audience.STAFF)
    assert run(db, row, PILOT_ONLY, sender=sender, queue=queue).outcome == "sent"


@pytest.mark.parametrize("how", ["flag", "email"])
def test_pilot_joiner_gets_real_messages(db, joiner, sender, queue, how):
    settings = PILOT_ONLY
    if how == "flag":
        joiner.pilot = True
        db.commit()
    else:
        settings = Settings(
            enabled=True, send_enabled=True, pilot_allowlist=("example.joiner@gmail.com",)
        )
    assert run(db, add(db, joiner), settings, sender=sender, queue=queue).outcome == "sent"


# --- failures -------------------------------------------------------------------------


def test_provider_error_retries_then_fails(db, joiner, queue):
    flaky = StubSender(fail_with=SendError("503 from Gmail"))
    settings = Settings(enabled=True, send_enabled=True, pilot_allowlist=("*",), max_attempts=2)
    row = add(db, joiner)
    first = run(db, row, settings, sender=flaky, queue=queue)
    assert first.retry and first.outcome == "retry"
    db.expire_all()
    r = db.get(Outbox, row.id)
    assert (r.status, r.attempts, r.sent_at) == (OutboxStatus.PENDING, 1, None)
    assert "503" in r.last_error
    second = run(db, row, settings, sender=flaky, queue=queue)
    assert (second.outcome, second.retry) == ("failed", False)
    assert status(db, row) == OutboxStatus.FAILED
    assert events(db, row) == ["queued", "send_error", "failed"]


def test_permanent_error_fails_at_once(db, joiner, queue, sender):
    sender.fail_with = SendError("chat: users/42 has no DM (app not added)", permanent=True)
    row = add(db, joiner)
    r = run(db, row, sender=sender, queue=queue)
    assert (r.outcome, r.retry) == ("failed", False)
    db.expire_all()
    got = db.get(Outbox, row.id)
    assert (got.status, got.attempts) == (OutboxStatus.FAILED, 1)
    assert got.last_error.startswith("permanent: chat:")


def test_failed_attempts_do_not_use_up_the_cap(db, joiner, queue, sender):
    flaky = StubSender(fail_with=SendError("nope"))
    for _ in range(3):
        run(db, add(db, joiner), sender=flaky, queue=queue)
    assert run(db, add(db, joiner), sender=sender, queue=queue).outcome == "sent"


def test_unclear_error_is_never_retried(db, joiner, queue):
    timeout = StubSender(fail_with=TimeoutError("read timed out"))
    row = add(db, joiner)
    r = run(db, row, sender=timeout, queue=queue)
    assert (r.outcome, r.retry) == ("failed", False)
    assert "unclear" in r.detail


def test_row_left_sending_is_not_resent(db, joiner, sender, queue):
    row = add(db, joiner)
    row.status = OutboxStatus.SENDING  # as if the instance died mid-send
    db.commit()
    assert run(db, row, sender=sender, queue=queue).outcome == "interrupted"
    assert status(db, row) == OutboxStatus.FAILED and sender.sent == []


# --- HTTP route -------------------------------------------------------------------------


@pytest.fixture
def client(db, sender, queue):
    def use(settings: Settings) -> TestClient:
        app.dependency_overrides.update(
            {
                get_db: lambda: db,
                get_settings: lambda: settings,
                get_sender: lambda: sender,
                get_task_queue: lambda: queue,
                get_now: lambda: at(10),
            }
        )
        return TestClient(app)

    try:
        yield use
    finally:
        app.dependency_overrides.clear()


def test_route_rejects_call_without_token(client, db, joiner, sender):
    row = add(db, joiner)
    prod = Settings(
        enabled=True, send_enabled=True, pilot_allowlist=("*",), oidc_audiences=("https://orch",)
    )
    assert client(prod).post(f"/tasks/dispatch/{row.id}").status_code == 401
    assert sender.sent == []


def test_route_dispatches(client, db, joiner, sender):
    row = add(db, joiner)
    dev = Settings(
        enabled=True, send_enabled=True, pilot_allowlist=("*",), allow_unauthenticated_dev=True
    )
    r = client(dev).post(f"/tasks/dispatch/{row.id}")
    assert (r.status_code, r.json()["outcome"]) == (200, "sent")
    assert len(sender.sent) == 1


def test_route_asks_cloud_tasks_to_retry(client, db, joiner, sender):
    sender.fail_with = SendError("quota")
    row = add(db, joiner)
    dev = Settings(
        enabled=True, send_enabled=True, pilot_allowlist=("*",), allow_unauthenticated_dev=True
    )
    r = client(dev).post(f"/tasks/dispatch/{row.id}")
    assert (r.status_code, r.json()["outcome"]) == (503, "retry")
