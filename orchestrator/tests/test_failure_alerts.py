"""A message that fails for good tells HR (dispatcher._alert_hr)."""

from __future__ import annotations

from dataclasses import replace

from sqlalchemy import select

from onboarding_orchestrator.clients import SendError, StubSender
from onboarding_orchestrator.db import Audience, Channel, Outbox, OutboxStatus, Person
from onboarding_orchestrator.messaging.dispatcher import ALERT_KIND
from onboarding_orchestrator.messaging.outbox import dispatch_path
from onboarding_orchestrator.settings import Settings

from .test_outbox import add, joiner, queue, run, sender, status  # noqa: F401 - fixtures

HR = "pratishtha@bigsteptech.com"
LIVE_HR = Settings(
    enabled=True,
    send_enabled=True,
    pilot_allowlist=("*",),
    staff_emails=(("pratishtha", HR),),
)
BROKEN = SendError("chat: users/42 has no DM (app not added)", permanent=True)


def alerts(db) -> list[Outbox]:
    db.expire_all()
    rows = db.scalars(select(Outbox).order_by(Outbox.id)).all()
    return [r for r in rows if r.payload.get("kind") == ALERT_KIND]


def test_failed_message_alerts_hr(db, joiner, queue):  # noqa: F811
    row = add(db, joiner)
    r = run(db, row, LIVE_HR, sender=StubSender(fail_with=BROKEN), queue=queue)
    assert r.outcome == "failed"
    [a] = alerts(db)
    assert (a.channel, a.audience, a.recipient) == (Channel.EMAIL, Audience.STAFF, HR)
    assert a.status == OutboxStatus.PENDING and a.joiner_id is None
    assert a.idempotency_key == f"alert|{ALERT_KIND}|{row.id}|{HR}"
    assert a.payload["outbox_id"] == row.id
    assert joiner.name in a.payload["subject"]
    body = a.payload["body"]
    assert "app not added" in body and "example.joiner@gmail.com" in body
    assert (dispatch_path(a.id), a.send_after) in queue.tasks.values()
    assert a.cloud_task_name in queue.tasks


def test_alert_goes_out_like_any_staff_message(db, joiner, queue, sender):  # noqa: F811
    row = add(db, joiner)
    run(db, row, LIVE_HR, sender=StubSender(fail_with=BROKEN), queue=queue)
    [a] = alerts(db)
    assert run(db, a, LIVE_HR, sender=sender, queue=queue).outcome == "sent"
    assert [m.recipient for m in sender.sent] == [HR]


def test_interrupted_and_unclear_rows_alert_too(db, joiner, queue, sender):  # noqa: F811
    stuck = add(db, joiner)
    stuck.status = OutboxStatus.SENDING
    db.commit()
    assert run(db, stuck, LIVE_HR, sender=sender, queue=queue).outcome == "interrupted"
    unclear = add(db, joiner)
    run(db, unclear, LIVE_HR, sender=StubSender(fail_with=TimeoutError("read")), queue=queue)
    assert [a.payload["outbox_id"] for a in alerts(db)] == [stuck.id, unclear.id]
    assert "arrived" in alerts(db)[0].payload["body"]


def test_retry_then_give_up_alerts_once(db, joiner, queue):  # noqa: F811
    flaky = StubSender(fail_with=SendError("503 from Gmail"))
    settings = replace(LIVE_HR, max_attempts=2)
    row = add(db, joiner)
    assert run(db, row, settings, sender=flaky, queue=queue).outcome == "retry"
    assert alerts(db) == []
    assert run(db, row, settings, sender=flaky, queue=queue).outcome == "failed"
    assert len(alerts(db)) == 1


def test_cancelled_and_skipped_rows_do_not_alert(db, joiner, queue, sender):  # noqa: F811
    settings = replace(LIVE_HR, pilot_allowlist=())
    assert run(db, add(db, joiner), settings, sender=sender, queue=queue).outcome == "skipped"
    assert alerts(db) == []


def test_failed_alert_does_not_alert_again(db, joiner, queue):  # noqa: F811
    broken = StubSender(fail_with=BROKEN)
    run(db, add(db, joiner), LIVE_HR, sender=broken, queue=queue)
    [a] = alerts(db)
    assert run(db, a, LIVE_HR, sender=broken, queue=queue).outcome == "failed"
    assert status(db, a) == OutboxStatus.FAILED
    assert len(alerts(db)) == 1


def test_hr_on_chat_gets_it_in_chat(db, joiner, queue):  # noqa: F811
    db.add(Person(name="Pratishtha", email=HR, chat_user_id="users/77", roles=["pratishtha"]))
    db.commit()
    run(db, add(db, joiner), LIVE_HR, sender=StubSender(fail_with=BROKEN), queue=queue)
    [a] = alerts(db)
    assert (a.channel, a.recipient) == (Channel.CHAT, "users/77")


def test_nobody_set_up_still_fails_the_row(db, joiner, queue):  # noqa: F811
    settings = Settings(enabled=True, send_enabled=True, pilot_allowlist=("*",))
    row = add(db, joiner)
    assert run(db, row, settings, sender=StubSender(fail_with=BROKEN), queue=queue).outcome == (
        "failed"
    )
    assert status(db, row) == OutboxStatus.FAILED
    assert alerts(db) == []


def test_message_without_joiner_names_the_channel(db, queue):  # noqa: F811
    row = add(db, None, audience=Audience.STAFF)
    run(db, row, LIVE_HR, sender=StubSender(fail_with=BROKEN), queue=queue)
    [a] = alerts(db)
    assert a.payload["subject"] == "Not sent: email"
