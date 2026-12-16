"""The reminder planner (flow C): which reminders are due, and the sweep that queues them.

Dates follow the tracker's example joiner: offer accepted Monday 7 Dec 2026,
joining Monday 4 Jan 2027, no holidays.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from onboarding_orchestrator.catalog import get_catalog
from onboarding_orchestrator.clients import StubTaskQueue, get_task_queue
from onboarding_orchestrator.db import Channel, Outbox, Person, get_db, get_session
from onboarding_orchestrator.engine import JoinerProfile, TaskStatus, WorkCalendar, WorkMode
from onboarding_orchestrator.engine import due_date as engine_due_date
from onboarding_orchestrator.joiners import service
from onboarding_orchestrator.joiners.api import get_planner
from onboarding_orchestrator.main import app
from onboarding_orchestrator.messaging.dispatcher import get_now
from onboarding_orchestrator.messaging.policy import IST
from onboarding_orchestrator.messaging.reminders import TaskView, reminders_due, run_sweep
from onboarding_orchestrator.settings import Settings, get_settings

from .test_db import example

CAT = get_catalog()
CAL = WorkCalendar()
P = JoinerProfile(date(2026, 12, 7), date(2027, 1, 4), WorkMode.WFO, is_fresher=True)
JOINER_EMAIL = "example.joiner@gmail.com"
STAFF = (
    ("pratishtha", "pratishtha@bigsteptech.com"),
    ("shweta", "shweta@bigsteptech.com"),
    ("niranjan", "niranjan@bigsteptech.com"),
    ("partap", "partap@bigsteptech.com"),
)
ON = Settings(enabled=True, staff_emails=STAFF)


def at(m: int, d: int, h: int = 10, mi: int = 30) -> datetime:
    return datetime(2027 if m == 1 else 2026, m, d, h, mi, tzinfo=IST)


def due(code: str) -> date | None:
    return engine_due_date(CAT.get(code), P, CAL)


def plan(code: str, now: datetime, **view) -> list[tuple]:
    t = CAT.get(code)
    v = TaskView(due_on=view.pop("due_on", due(code)), **view)
    rs = reminders_due(t, v, doj=P.doj, now=now, cal=CAL, rules=CAT.rules, reminder_time=time(10))
    return [(r.kind, r.roles, r.severity.value) for r in rs]


# ---- RULE-02, the standard ladder ---------------------------------------------


def test_ladder_reminds_owner_then_escalates():
    assert due("ONB-001") == date(2026, 12, 7)
    assert plan("ONB-001", at(12, 7)) == [("escalation:on_due", ("recruiter",), "normal")]
    assert plan("ONB-001", at(12, 8)) == [
        ("escalation:one_day_late", ("recruiter", "pratishtha"), "normal")
    ]
    assert plan("ONB-001", at(12, 9)) == [
        ("escalation:two_days_late", ("pratishtha", "shweta"), "urgent")
    ]


def test_nothing_before_reminder_time_or_once_done():
    assert plan("ONB-001", at(12, 7, 9, 59)) == []
    done = {"status": TaskStatus.COMPLETED}
    assert plan("ONB-001", at(12, 9), **done) == []


def test_late_counts_working_days():
    # Due Friday 1 Jan; Monday 4 Jan is the first working day late.
    assert plan("ONB-009", at(1, 4), due_on=date(2027, 1, 1))[0][0] == "escalation:one_day_late"


def test_agent_tasks_skip_the_due_day_reminder_but_not_follow_ups():
    # ONB-015: agent_does_it, due Friday 1 Jan (DOJ - 2 is a Saturday).
    assert due("ONB-015") == date(2027, 1, 1)
    assert plan("ONB-015", at(1, 1)) == [("follow_up:0:on_due", ("pratishtha", "shweta"), "urgent")]


# ---- follow_up triggers --------------------------------------------------------


def test_days_after_sent():
    days = {d: plan("ONB-002", at(12, d)) for d in (7, 8, 9, 10)}
    fu = [d for d, rs in days.items() if any(k.startswith("follow_up") for k, *_ in rs)]
    assert fu == [8, 9]
    assert ("follow_up:0:days_after_sent", ("new_joiner",), "normal") in days[8]


def test_days_before_joining_move_to_the_working_day_before():
    hits = [
        d
        for d in (date(2026, 12, 29) + timedelta(days=n) for n in range(6))
        if any(k.startswith("follow_up") for k, *_ in plan("ONB-007", at(d.month, d.day)))
    ]
    assert hits == [date(2026, 12, 30), date(2027, 1, 1)]  # DOJ-5 Wed, DOJ-3 Fri


def test_every_n_days_moves_forward_past_weekends():
    # ONB-010: every 3 days from Friday 1 Jan -> Mon 4 Jan (from Sun 3), Thu 7 Jan.
    hits = [
        d
        for d in range(2, 9)
        if any(k.startswith("follow_up") for k, *_ in plan("ONB-010", at(1, d)))
    ]
    assert hits == [4, 7]


def test_session_reminder_an_hour_before():
    s = at(1, 4, 11, 0)

    def session(now, **view):
        return [r for r in plan("ONB-030", now, **view) if r[0].startswith("follow_up")]

    assert session(at(1, 4, 9, 59), session_at=s) == []
    assert session(at(1, 4, 10, 0), session_at=s) == [
        ("follow_up:0:minutes_before_session", ("new_joiner", "akash"), "normal")
    ]
    assert session(s, session_at=s) == []
    assert session(at(1, 4, 10, 0)) == []  # no session booked yet


def test_laptop_not_arrived_alerts_admin_then_escalates_after_two_hours():
    # Confirmed 2026-12-15: the 2 hours count from the 10:30 check, not from the answer.
    answered = {"outcome": "no", "outcome_at": at(1, 4, 11, 15)}
    first = plan("ONB-017", at(1, 4, 11, 16), **answered)
    assert first == [("follow_up:0:on_outcome", ("partap",), "urgent")]
    serious = ("follow_up:1:on_outcome", ("shweta", "niranjan"), "serious")
    assert serious not in plan("ONB-017", at(1, 4, 12, 29), **answered)
    assert serious in plan("ONB-017", at(1, 4, 12, 30), **answered)


def test_delayed_alert_stops_once_resolved():
    answered = {"outcome": "no", "outcome_at": at(1, 4, 10, 40)}
    done = plan("ONB-017", at(1, 4, 12, 40), status=TaskStatus.COMPLETED, **answered)
    assert [k for k, *_ in done] == ["follow_up:0:on_outcome"]
    changed = plan("ONB-017", at(1, 4, 12, 40), outcome="yes", outcome_at=at(1, 4, 10, 40))
    assert not [k for k, *_ in changed if k.startswith("follow_up")]


def test_answer_alert_goes_even_when_task_is_done():
    rs = plan(
        "ONB-061",
        at(2, 16),
        status=TaskStatus.COMPLETED,
        outcome="unhappy",
        outcome_at=at(2, 16, 10, 0),
    )
    assert rs == [("follow_up:0:on_outcome", ("pratishtha",), "urgent")]


# ---- the sweep, on the rolled-back test database ------------------------------


@pytest.fixture
def joiner(db, planner):
    return service.create_joiner(db, example(), planner, "test")


def rows(db, joiner_id: int) -> list[Outbox]:
    return list(db.scalars(select(Outbox).where(Outbox.joiner_id == joiner_id).order_by(Outbox.id)))


def keyed(db, joiner_id: int, part: str) -> list[Outbox]:
    return [r for r in rows(db, joiner_id) if part in r.idempotency_key]


def test_sweep_does_nothing_while_disabled(db, planner, joiner):
    r = run_sweep(db, planner, Settings(), StubTaskQueue(), at(12, 8))
    assert r.disabled and rows(db, joiner.id) == []


def test_sweep_queues_once_and_schedules(db, planner, joiner):
    queue = StubTaskQueue()
    first = run_sweep(db, planner, ON, queue, at(12, 8))
    assert first.queued and len(queue.tasks) == len(first.queued)

    late = keyed(db, joiner.id, "|ONB-001|escalation:one_day_late|2026-12-07|")
    assert [(r.recipient, r.channel) for r in late] == [
        ("pratishtha@bigsteptech.com", Channel.EMAIL)
    ]
    assert f"j{joiner.id} ONB-001 recruiter" in first.unresolved  # no recruiter set yet
    sent = keyed(db, joiner.id, "|ONB-002|follow_up:0:days_after_sent|")
    assert [(r.recipient, r.audience.value) for r in sent] == [(JOINER_EMAIL, "joiner")]
    assert sent[0].payload["kind"] == "follow_up:0:days_after_sent"
    assert all(r.cloud_task_name for r in rows(db, joiner.id))

    again = run_sweep(db, planner, ON, queue, at(12, 8, 15, 0))
    assert again.queued == []


def test_staff_with_chat_id_get_a_chat_message(db, planner, joiner):
    db.add(Person(name="Shweta", email="s@b.com", chat_user_id="users/42", roles=["shweta"]))
    db.flush()
    run_sweep(db, planner, ON, StubTaskQueue(), at(12, 9))
    late = keyed(db, joiner.id, "|ONB-001|escalation:two_days_late|")
    assert {(r.recipient, r.channel) for r in late} == {
        ("pratishtha@bigsteptech.com", Channel.EMAIL),
        ("users/42", Channel.CHAT),
    }


def test_joiners_own_manager_is_used(db, planner, joiner):
    boss = Person(name="Manager", email="manager@bigsteptech.com", roles=[])
    db.add(boss)
    db.flush()
    joiner.manager_id = boss.id
    db.flush()
    run_sweep(db, planner, ON, StubTaskQueue(), at(12, 30))
    fu = keyed(db, joiner.id, "|ONB-007|follow_up:0:days_before_doj|")
    assert "manager@bigsteptech.com" in {r.recipient for r in fu}


def test_session_reminder_to_the_joiner_skips_the_cap(db, planner, joiner):
    # Held to the next day by the 3-a-day cap, it would arrive after the session.
    from onboarding_orchestrator.db import Audience, TaskInstance

    inst = db.scalars(
        select(TaskInstance).where(
            TaskInstance.joiner_id == joiner.id, TaskInstance.task_code == "ONB-030"
        )
    ).one()
    inst.session_at = at(1, 4, 11, 0)
    db.flush()
    run_sweep(db, planner, ON, StubTaskQueue(), at(1, 4, 10, 5))
    rows = keyed(db, joiner.id, "|ONB-030|follow_up:0:minutes_before_session|")
    [to_joiner] = [r for r in rows if r.audience == Audience.JOINER]
    assert to_joiner.exempt is True


def test_pre_joining_reminders_go_twice_as_fast_in_the_last_3_days():
    # HR (2026-12-15): RULE-04 is about the pre-joining checklist (stages 1 and 2).
    # Joining on Thu 14 Jan: ONB-010's "every 3 days" becomes daily from Mon 11.
    p = JoinerProfile(date(2026, 12, 7), date(2027, 1, 14), WorkMode.WFO, is_fresher=True)
    t = CAT.get("ONB-010")
    d = engine_due_date(t, p, CAL)
    rule = CAT.rules.last_days_before_joining
    off = CAT.rules.model_copy(
        update={"last_days_before_joining": rule.model_copy(update={"enabled": False})}
    )

    def days(rules):
        out = []
        for n in range(1, 14):
            day = date(2027, 1, n)
            now = datetime.combine(day, time(10, 30), IST)
            rs = reminders_due(
                t,
                TaskView(due_on=d),
                doj=p.doj,
                now=now,
                cal=CAL,
                rules=rules,
                reminder_time=time(10),
            )
            if any(r.kind.endswith(":every_days") for r in rs):
                out.append(day.day)
        return out

    assert rule.enabled and rule.stages == (1, 2)
    assert days(off) == [7, 11, 13]
    assert days(CAT.rules) == [7, 11, 12, 13]


def test_twice_as_fast_window_is_3_working_days():
    rule = CAT.rules.last_days_before_joining
    thu = date(2027, 1, 14)
    assert rule.applies(2, date(2027, 1, 11), thu, CAL)  # Mon, Tue, Wed before a Thursday
    assert not rule.applies(2, date(2027, 1, 8), thu, CAL)  # before the window
    assert not rule.applies(2, thu, thu, CAL)  # joining day itself
    assert not rule.applies(3, date(2027, 1, 12), thu, CAL)  # not a pre-joining task
    # A Monday joiner: Wed, Thu, Fri, not the weekend.
    mon = date(2027, 1, 4)
    assert rule.applies(1, date(2026, 12, 30), mon, CAL)
    assert not rule.applies(1, date(2026, 12, 29), mon, CAL)


# ---- the HTTP side -------------------------------------------------------------


@pytest.fixture
def client(db, planner):
    queue = StubTaskQueue()
    app.dependency_overrides.update(
        {
            get_session: lambda: db,
            get_db: lambda: db,
            get_planner: lambda: planner,
            get_task_queue: lambda: queue,
            get_settings: lambda: Settings(
                enabled=True, staff_emails=STAFF, allow_unauthenticated_dev=True
            ),
        }
    )
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def test_answer_is_checked_and_its_alert_queued(client, db, planner, joiner):
    url = f"/api/joiners/{joiner.id}/tasks/ONB-017/outcome"
    assert client.put(url, json={"outcome": "maybe"}).status_code == 422
    r = client.put(url, json={"outcome": "no"})
    assert r.status_code == 200 and r.json()["outcome"] == "no"

    soon = datetime.now(UTC) + timedelta(minutes=1)
    app.dependency_overrides[get_now] = lambda: soon
    r = client.post("/jobs/sweep")
    assert r.status_code == 200 and r.json()["outcome"] == "planned"
    alert = keyed(db, joiner.id, "|ONB-017|follow_up:0:on_outcome|")
    assert [(r.recipient, r.payload["severity"]) for r in alert] == [
        ("partap@bigsteptech.com", "urgent")
    ]
    assert keyed(db, joiner.id, "|ONB-017|follow_up:1:") == []  # not 2 hours yet


def test_session_time_needs_a_time_zone(client, joiner):
    url = f"/api/joiners/{joiner.id}/tasks/ONB-030/session"
    assert client.put(url, json={"starts_at": "2027-01-04T11:00:00"}).status_code == 422
    r = client.put(url, json={"starts_at": "2027-01-04T11:00:00+05:30"})
    assert r.status_code == 200


def test_plan_route_needs_a_token(client):
    app.dependency_overrides[get_settings] = lambda: Settings(
        enabled=True, oidc_audiences=("https://orch",)
    )
    assert client.post("/jobs/sweep").status_code == 401


def test_sweep_gives_a_lost_row_a_new_cloud_task(db, planner, joiner):
    from onboarding_orchestrator.db import Audience
    from onboarding_orchestrator.messaging import outbox

    row = outbox.enqueue(
        db,
        key="test|lost",
        channel=Channel.EMAIL,
        audience=Audience.STAFF,
        recipient="hr@bigsteptech.com",
        payload={"subject": "x", "body": "y"},
        send_after=at(12, 8, 9, 0),
        actor="test",
        joiner_id=joiner.id,
    )
    db.commit()
    queue = StubTaskQueue()
    assert row.id not in run_sweep(db, planner, ON, queue, at(12, 8, 9, 5)).rescheduled
    assert row.id in run_sweep(db, planner, ON, queue, at(12, 8, 9, 30)).rescheduled
