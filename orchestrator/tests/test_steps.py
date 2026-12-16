"""Fixed-time day-one steps (flow C, messaging.actions); the joiner starts Mon 4 Jan 2027."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from onboarding_orchestrator.clients import StubSender, StubTaskQueue, get_sender, get_task_queue
from onboarding_orchestrator.db import (
    Approval,
    Audience,
    Channel,
    JobRun,
    Outbox,
    OutboxStatus,
    TaskInstance,
    get_db,
)
from onboarding_orchestrator.engine import TaskStatus
from onboarding_orchestrator.joiners import service
from onboarding_orchestrator.joiners.api import get_planner
from onboarding_orchestrator.joiners.schemas import JoinerUpdate
from onboarding_orchestrator.main import app
from onboarding_orchestrator.messaging.actions import run_name, run_step, step_at
from onboarding_orchestrator.messaging.dispatcher import dispatch, get_now
from onboarding_orchestrator.messaging.policy import IST
from onboarding_orchestrator.messaging.reminders import run_sweep
from onboarding_orchestrator.settings import Settings, get_settings

from .test_db import example

JOINER_EMAIL = "example.joiner@gmail.com"
ON = Settings(enabled=True, staff_emails=(("pratishtha", "pratishtha@bigsteptech.com"),))


def jan4(h: int, m: int = 0) -> datetime:
    return datetime(2027, 1, 4, h, m, tzinfo=IST)


@pytest.fixture
def joiner(db, planner):
    return service.create_joiner(db, example(), planner, "test")


def at_of(planner, code: str) -> int:
    t = planner.catalog.get(code)
    return int(step_at(t, date(2027, 1, 4)).timestamp())


def run(db, planner, joiner, code, now, settings=ON):
    return run_step(db, planner, settings, now, joiner.id, code, at_of(planner, code))


def inst(db, joiner, code) -> TaskInstance:
    db.expire_all()
    return db.scalars(
        select(TaskInstance).where(
            TaskInstance.joiner_id == joiner.id, TaskInstance.task_code == code
        )
    ).one()


def outbox(db, joiner, part: str) -> list[Outbox]:
    rows = db.scalars(select(Outbox).where(Outbox.joiner_id == joiner.id)).all()
    return [r for r in rows if part in r.idempotency_key]


def test_step_times_follow_the_tracker(planner):
    times = {
        t.code: step_at(t, date(2027, 1, 4)).strftime("%H:%M")
        for t in planner.catalog.active
        if t.timing.time
    }
    assert times == {"ONB-016": "10:00", "ONB-017": "10:30", "ONB-038": "15:00"}


def test_sweep_books_the_day_one_steps_once(db, planner, joiner):
    queue = StubTaskQueue()
    r = run_sweep(db, planner, ON, queue, datetime(2027, 1, 3, 10, 30, tzinfo=IST))
    assert r.steps_scheduled == [
        run_name(joiner.id, "ONB-016", jan4(10)),
        run_name(joiner.id, "ONB-017", jan4(10, 30)),
        run_name(joiner.id, "ONB-038", jan4(15)),
    ]
    path, when = queue.tasks[run_name(joiner.id, "ONB-016", jan4(10))]
    assert (path, when) == (
        f"/tasks/run/{joiner.id}/ONB-016?at={int(jan4(10).timestamp())}",
        jan4(10),
    )
    again = run_sweep(db, planner, ON, queue, datetime(2027, 1, 3, 10, 35, tzinfo=IST))
    assert again.steps_scheduled == []


def test_welcome_is_sent_once_and_completes_the_task(db, planner, joiner):
    r = run(db, planner, joiner, "ONB-016", jan4(10))
    assert r.outcome == "ran"
    [row] = outbox(db, joiner, "|ONB-016|a0|")
    assert (row.recipient, row.audience, row.exempt) == (JOINER_EMAIL, Audience.JOINER, True)
    assert row.payload["subject"] == "Welcome to BigStep, Example!"
    t = inst(db, joiner, "ONB-016")
    assert (t.status, t.completed_on, t.completed_by) == (
        TaskStatus.COMPLETED,
        date(2027, 1, 4),
        "agent",
    )
    assert run(db, planner, joiner, "ONB-016", jan4(10, 5)).outcome == "done"
    assert len(outbox(db, joiner, "|ONB-016|a0|")) == 1


def test_laptop_check_waits_for_the_answer(db, planner, joiner):
    assert run(db, planner, joiner, "ONB-017", jan4(10, 30)).outcome == "ran"
    [row] = outbox(db, joiner, "|ONB-017|a0|")
    assert row.payload["answers"] == ["yes", "no"]
    assert row.payload["kind"] == "question"
    assert inst(db, joiner, "ONB-017").status == TaskStatus.IN_PROGRESS
    assert run(db, planner, joiner, "ONB-017", jan4(10, 40)).outcome == "done"


def test_checklist_is_drafted_for_pratishtha_first(db, planner, joiner):
    assert run(db, planner, joiner, "ONB-038", jan4(15)).outcome == "ran"
    t = inst(db, joiner, "ONB-038")
    assert t.status == TaskStatus.WAITING_FOR_APPROVAL
    [a] = db.scalars(select(Approval).where(Approval.task_instance_id == t.id)).all()
    assert (a.kind, a.draft["to"], a.draft["subject"]) == (
        "draft",
        [{"role": "new_joiner", "address": JOINER_EMAIL, "channel": "email", "audience": "joiner"}],
        "Your first-day checklist",
    )
    [review] = outbox(db, joiner, "|ONB-038|review|")
    assert (review.recipient, review.audience, review.exempt) == (
        "pratishtha@bigsteptech.com",
        Audience.STAFF,
        False,
    )
    assert review.payload["approval_id"] == a.id
    assert outbox(db, joiner, "|ONB-038|a0|") == []  # nothing to the joiner yet


def test_moved_joining_date_makes_the_old_run_stale(db, planner, joiner):
    service.update_joiner(db, joiner.id, JoinerUpdate(doj=date(2027, 1, 11)), planner, "test")
    assert run(db, planner, joiner, "ONB-016", jan4(10)).outcome == "stale"


def test_early_call_retries_and_late_one_is_missed(db, planner, joiner):
    early = run(db, planner, joiner, "ONB-016", jan4(9, 50))
    assert (early.outcome, early.retry) == ("early", True)
    assert run(db, planner, joiner, "ONB-016", jan4(12, 1)).outcome == "missed"
    assert outbox(db, joiner, "|ONB-016|") == []
    assert db.scalars(select(JobRun.status).where(JobRun.job == "action")).all() == ["missed"]
    assert run(db, planner, joiner, "ONB-016", jan4(12, 5)).outcome == "done"


def test_nothing_while_disabled(db, planner, joiner):
    assert run(db, planner, joiner, "ONB-016", jan4(10), Settings()).outcome == "disabled"


def test_sweep_runs_a_step_whose_cloud_task_was_lost(db, planner, joiner):
    r = run_sweep(db, planner, ON, StubTaskQueue(), jan4(10, 10))
    assert r.steps_run[f"j{joiner.id} ONB-016"] == "ran"
    assert len(outbox(db, joiner, "|ONB-016|a0|")) == 1


def test_no_due_day_reminder_for_a_fixed_time_step(db, planner, joiner):
    run_sweep(db, planner, ON, StubTaskQueue(), jan4(10, 30))
    assert outbox(db, joiner, "|ONB-038|escalation:on_due|") == []


@pytest.mark.parametrize(("exempt_on", "outcome"), [(True, "sent"), (False, "deferred")])
def test_welcome_skips_the_daily_cap_while_exempt(db, planner, joiner, exempt_on, outcome):
    # HR (2026-12-15): the 10:00 welcome goes at 10:00 even if the joiner already
    # had 3 messages today. Off, the cap pushes it to the next morning.
    for n in range(3):
        db.add(
            Outbox(
                idempotency_key=f"earlier-{n}",
                joiner_id=joiner.id,
                channel=Channel.EMAIL,
                audience=Audience.JOINER,
                recipient=JOINER_EMAIL,
                payload={},
                send_after=jan4(9),
                status=OutboxStatus.SENT,
                sent_at=jan4(9, n),
            )
        )
    run(db, planner, joiner, "ONB-016", jan4(10))
    db.commit()
    [row] = outbox(db, joiner, "|ONB-016|a0|")
    live = Settings(
        enabled=True, send_enabled=True, pilot_allowlist=("*",), fixed_time_exempt=exempt_on
    )
    r = dispatch(
        db, row.id, settings=live, sender=StubSender(), queue=StubTaskQueue(), now=jan4(10)
    )
    assert r.outcome == outcome
    if outcome == "deferred":
        db.expire_all()
        assert db.get(Outbox, row.id).send_after == datetime(2027, 1, 5, 9, tzinfo=IST)
        assert db.get(Outbox, row.id).status == OutboxStatus.PENDING


def _joiner_row(db, joiner, key, *, exempt=False):
    row = Outbox(
        idempotency_key=key,
        joiner_id=joiner.id,
        channel=Channel.EMAIL,
        audience=Audience.JOINER,
        recipient=JOINER_EMAIL,
        payload={"subject": "Your buddy", "body": "Meet your buddy"},
        send_after=jan4(10),
        exempt=exempt,
    )
    db.add(row)
    db.commit()
    return row


LIVE = Settings(enabled=True, send_enabled=True, pilot_allowlist=("*",), fixed_time_exempt=True)


def go(db, row, now):
    return dispatch(db, row.id, settings=LIVE, sender=StubSender(), queue=StubTaskQueue(), now=now)


def test_on_joining_day_the_welcome_goes_first(db, planner, joiner):
    # Decided 2026-12-15: nothing reaches the joiner on day one before the welcome.
    buddy = _joiner_row(db, joiner, f"j{joiner.id}|ONB-029|a0|x|{JOINER_EMAIL}")
    r = go(db, buddy, jan4(10))
    assert (r.outcome, r.detail) == ("deferred", "before_welcome")
    db.expire_all()
    assert db.get(Outbox, buddy.id).send_after == jan4(10, 5)

    run(db, planner, joiner, "ONB-016", jan4(10))
    db.commit()
    [welcome] = outbox(db, joiner, "|ONB-016|a0|")
    assert go(db, welcome, jan4(10, 1)).outcome == "sent"
    assert go(db, buddy, jan4(10, 5)).outcome == "sent"


def test_timed_rows_do_not_wait_for_the_welcome(db, planner, joiner):
    reminder = _joiner_row(db, joiner, f"j{joiner.id}|ONB-030|s|x|{JOINER_EMAIL}", exempt=True)
    assert go(db, reminder, jan4(10)).outcome == "sent"


def test_a_missed_welcome_stops_holding_the_rest(db, planner, joiner):
    buddy = _joiner_row(db, joiner, f"j{joiner.id}|ONB-029|a0|x|{JOINER_EMAIL}")
    assert go(db, buddy, jan4(12, 0)).outcome == "sent"  # 2 hours past 10:00


def test_other_days_are_not_held(db, planner, joiner):
    row = _joiner_row(db, joiner, f"j{joiner.id}|ONB-035|a0|x|{JOINER_EMAIL}")
    assert go(db, row, datetime(2027, 1, 6, 10, tzinfo=IST)).outcome == "sent"


def test_run_route(db, planner, joiner):
    queue = StubTaskQueue()
    dev = Settings(enabled=True, allow_unauthenticated_dev=True)
    clock = {"now": jan4(9, 0)}
    app.dependency_overrides.update(
        {
            get_db: lambda: db,
            get_settings: lambda: dev,
            get_planner: lambda: planner,
            get_task_queue: lambda: queue,
            get_sender: StubSender,
            get_now: lambda: clock["now"],
        }
    )
    try:
        url = f"/tasks/run/{joiner.id}/ONB-016?at={at_of(planner, 'ONB-016')}"
        c = TestClient(app)
        assert c.post(url).status_code == 503  # an hour early
        clock["now"] = jan4(10) + timedelta(seconds=5)
        r = c.post(url)
        assert (r.status_code, r.json()["outcome"], r.json()["queued"]) == (200, "ran", 1)
        [row] = outbox(db, joiner, "|ONB-016|a0|")
        assert row.cloud_task_name in queue.tasks
    finally:
        app.dependency_overrides.clear()
