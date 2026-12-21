"""A joiner added late (``tracked_from``): steps due before the agent took them on
are left to HR. No ladder, no follow-ups and no agent actions for them; Pratishtha
gets one list instead, and later steps do not wait for them.

The example joiner: offer accepted Mon 7 Dec 2026, joining Mon 4 Jan 2027. Added on
Mon 14 Dec, so ONB-001, 002, 004, 005 and 006 (due 7 and 8 Dec) are from before.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from onboarding_orchestrator.clients import StubTaskQueue
from onboarding_orchestrator.db import Outbox, get_session
from onboarding_orchestrator.engine import TaskStatus
from onboarding_orchestrator.joiners import service
from onboarding_orchestrator.joiners.api import get_planner
from onboarding_orchestrator.joiners.schemas import JoinerUpdate
from onboarding_orchestrator.main import app
from onboarding_orchestrator.messaging import actions
from onboarding_orchestrator.messaging.actions import Env, evaluate, sweep_actions
from onboarding_orchestrator.messaging.dispatcher import get_now
from onboarding_orchestrator.messaging.policy import IST
from onboarding_orchestrator.messaging.reminders import run_sweep
from onboarding_orchestrator.messaging.texts import get_messages
from onboarding_orchestrator.settings import Settings, get_settings

from .test_db import example

ADDED = date(2026, 12, 14)
EARLIER = ["ONB-001", "ONB-002", "ONB-005", "ONB-004", "ONB-006"]  # by due date
STAFF = ("pratishtha", "shweta", "niranjan", "partap")
ON = Settings(
    enabled=True,
    staff_emails=tuple((r, f"{r}@bigsteptech.com") for r in STAFF),
    dashboard_url="https://hr.example.com",
)


def at(y, m, d, h=10, mi=30) -> datetime:
    return datetime(y, m, d, h, mi, tzinfo=IST)


@pytest.fixture(autouse=True)
def links(monkeypatch):
    """HR has filled in every link, so nothing waits for one."""
    m = get_messages()
    filled = replace(m, links={k: f"https://example.com/{k}" for k in m.links})
    monkeypatch.setattr(actions, "get_messages", lambda: filled)


@pytest.fixture
def late(db, planner):
    return service.create_joiner(db, example(tracked_from=ADDED), planner, "test")


@pytest.fixture
def on_time(db, planner):
    data = example(personal_email="on.time@gmail.com", name="On Time")
    return service.create_joiner(db, data, planner, "test")


def rows(db, joiner_id: int, part: str = "") -> list[Outbox]:
    got = db.scalars(select(Outbox).where(Outbox.joiner_id == joiner_id).order_by(Outbox.id))
    return [r for r in got if part in r.idempotency_key]


def states(db, planner, j, now) -> dict[str, set[str]]:
    env = Env(db, planner, ON, actions.get_messages(), now, actions._claimed(db, j))
    tasks = {t.code: t for t in planner.catalog.active if t.actions}
    out = {}
    for inst in j.tasks:
        if inst.task_code in tasks:
            out[inst.task_code] = {
                st.state if not st.reasons else f"{st.state}: {'; '.join(st.reasons)}"
                for st in evaluate(env, j, inst, tasks[inst.task_code])
            }
    return out


# ---- reminders -------------------------------------------------------------------


def test_older_steps_get_no_late_reminders(db, planner, late, on_time):
    run_sweep(db, planner, ON, StubTaskQueue(), at(2026, 12, 14))
    for code in EARLIER:
        assert rows(db, late.id, f"|{code}|") == [], code
    # The same steps for a joiner the agent has had from the start are chased as before.
    assert rows(db, on_time.id, "|ONB-001|escalation:two_days_late|")


def test_pratishtha_gets_one_list_of_the_older_steps(db, planner, late):
    queue = StubTaskQueue()
    run_sweep(db, planner, ON, queue, at(2026, 12, 14))
    run_sweep(db, planner, ON, queue, at(2026, 12, 15))  # not again the next day
    [row] = rows(db, late.id, "|catch_up|")
    assert row.recipient == "pratishtha@bigsteptech.com"
    assert row.payload["tasks"] == EARLIER
    assert "5 steps from before the agent started" in row.payload["subject"]
    body = row.payload["body"]
    assert "added on 14 Dec 2026" in body
    assert "- ONB-005 " in body and "due 07 Dec 2026" in body
    assert f"https://hr.example.com/joiners/{late.id}" in body


def test_the_list_leaves_out_steps_already_done(db, planner, late):
    service.set_task_status(db, late.id, "ONB-001", TaskStatus.COMPLETED, ADDED, "hr")
    run_sweep(db, planner, ON, StubTaskQueue(), at(2026, 12, 14))
    [row] = rows(db, late.id, "|catch_up|")
    assert "ONB-001" not in row.payload["tasks"]


def test_no_list_when_nothing_is_older(db, planner):
    j = service.create_joiner(db, example(tracked_from=date(2026, 12, 7)), planner, "test")
    run_sweep(db, planner, ON, StubTaskQueue(), at(2026, 12, 14))
    assert rows(db, j.id, "|catch_up|") == []
    assert rows(db, j.id, "|ONB-001|escalation:two_days_late|")  # chased as usual


def test_steps_due_from_the_start_day_are_chased(db, planner, late):
    # ONB-007 (manager, due Fri 1 Jan) is after the start: its ladder goes as usual.
    run_sweep(db, planner, ON, StubTaskQueue(), at(2027, 1, 5))
    assert rows(db, late.id, "|ONB-007|escalation:two_days_late|")


def test_letting_the_agent_do_them_brings_the_reminders_back(db, planner, late):
    service.update_joiner(db, late.id, JoinerUpdate(tracked_from=None), planner, "hr")
    run_sweep(db, planner, ON, StubTaskQueue(), at(2026, 12, 14))
    assert rows(db, late.id, "|ONB-001|escalation:two_days_late|")
    assert rows(db, late.id, "|catch_up|") == []


# ---- the agent's own actions ----------------------------------------------------------


def test_older_agent_steps_are_not_run(db, planner, late):
    r = sweep_actions(db, planner, ON, StubTaskQueue(), at(2026, 12, 14))
    for code in ("ONB-004", "ONB-005", "ONB-006"):
        assert f"j{late.id} {code}" not in r.ran, code
        assert rows(db, late.id, f"|{code}|") == [], code
    got = states(db, planner, late, at(2026, 12, 14))
    assert got["ONB-004"] == got["ONB-006"] == {"earlier"}


def test_later_steps_do_not_wait_for_older_ones(db, planner, late, on_time):
    # ONB-012 (due 1 Jan) depends on ONB-005, which is from before the agent started.
    now = at(2027, 1, 1)
    assert "waiting for ONB-005" not in str(states(db, planner, late, now)["ONB-012"])
    assert "waiting: waiting for ONB-005" in states(db, planner, on_time, now)["ONB-012"]


def test_a_late_timed_step_is_left_to_hr_not_missed(db, planner):
    # Added on the joining day after the 10:00 welcome: nothing is sent or marked missed.
    j = service.create_joiner(db, example(tracked_from=date(2027, 1, 5)), planner, "test")
    r = sweep_actions(db, planner, ON, StubTaskQueue(), at(2027, 1, 5, 13, 0))
    assert f"j{j.id} ONB-016" not in r.ran
    assert states(db, planner, j, at(2027, 1, 5, 13, 0))["ONB-016"] == {"earlier"}


# ---- API and page ----------------------------------------------------------------------


@pytest.fixture
def client(db, planner):
    app.dependency_overrides[get_session] = lambda: db
    app.dependency_overrides[get_planner] = lambda: planner
    app.dependency_overrides[get_settings] = lambda: ON
    app.dependency_overrides[get_now] = lambda: at(2026, 12, 14)
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


BODY = {
    "name": "Late Joiner",
    "personal_email": "late.joiner@gmail.com",
    "offer_accepted_on": "2026-12-07",
    "doj": "2027-01-04",
    "work_mode": "wfo",
}


def test_api_starts_the_agent_on_the_day_the_joiner_is_added(client):
    r = client.post("/api/joiners", json=BODY, params={"today": "2026-12-14"})
    assert r.status_code == 201, r.text
    assert r.json()["joiner"]["tracked_from"] == "2026-12-14"
    other = BODY | {"personal_email": "x@gmail.com", "tracked_from": "2026-12-07"}
    r = client.post("/api/joiners", json=other, params={"today": "2026-12-14"})
    assert r.json()["joiner"]["tracked_from"] == "2026-12-07"  # HR's own choice is kept


def test_page_shows_the_older_steps_and_hands_them_back(client, late):
    html = client.get(f"/joiners/{late.id}").text
    assert "Added late" in html
    assert "5 steps were due before the agent started on 14 Dec 2026" in html
    assert "Let the agent do them too" in html
    assert "Left to HR" in html
    r = client.patch(f"/api/joiners/{late.id}", json={"tracked_from": None})
    assert r.status_code == 200 and r.json()["joiner"]["tracked_from"] is None
    assert "Added late" not in client.get(f"/joiners/{late.id}").text
