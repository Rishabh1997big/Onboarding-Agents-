"""Scheduled reports (RPT-02..05) for the example joiner: offer accepted Mon 7 Dec 2026,
joining Mon 4 Jan 2027 (no holidays in the test calendar)."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from onboarding_orchestrator.clients import StubTaskQueue, get_task_queue
from onboarding_orchestrator.db import Channel, Outbox, get_db
from onboarding_orchestrator.engine import TaskStatus
from onboarding_orchestrator.joiners import service
from onboarding_orchestrator.joiners.api import get_planner
from onboarding_orchestrator.main import app
from onboarding_orchestrator.messaging.dispatcher import get_now
from onboarding_orchestrator.messaging.policy import IST
from onboarding_orchestrator.reports.build import build
from onboarding_orchestrator.reports.send import run_report
from onboarding_orchestrator.settings import Settings, get_settings

from .test_approvals import approval, pratishtha  # noqa: F401 - fixtures
from .test_db import example

STAFF = ("pratishtha", "shweta", "niranjan", "vidit")
ON = Settings(
    enabled=True,
    allow_unauthenticated_dev=True,
    staff_emails=tuple((r, f"{r}@bigsteptech.com") for r in STAFF),
)


def at(y, m, d, h=9, mi=30) -> datetime:
    return datetime(y, m, d, h, mi, tzinfo=IST)


@pytest.fixture
def joiner(db, planner):
    return service.create_joiner(db, example(), planner, "test")


def done(db, joiner, code, on: date | None = None):
    service.set_task_status(db, joiner.id, code, TaskStatus.COMPLETED, on, "test")


# ---- what each report says ---------------------------------------------------------


def test_daily_lists_late_steps_worst_first(db, planner, joiner):
    r = build(db, planner, "daily", date(2026, 12, 11))
    assert r.due and r.period == "2026-12-11"
    late = r.body.split("Late (")[1].split("\n\n")[0]
    assert "Example Joiner: ONB-005 Collect joining details from HR - Pratishtha" in late
    assert "4 working days late" in late
    assert "Joining in the next 7 days (0)\n- none" in r.body
    assert r.subject.startswith("Onboarding today: ")
    assert not build(db, planner, "daily", date(2026, 12, 12)).due  # Saturday


def test_daily_shows_waiting_approvals_and_who_starts_soon(db, planner, joiner, approval):  # noqa: F811
    r = build(db, planner, "daily", date(2026, 12, 31))
    assert "Joining in the next 7 days (1)\n- Example Joiner, Mon 04 Jan:" in r.body
    assert r.joiner_ids == [joiner.id]
    waiting = r.body.split("Approvals waiting (")[1].split("\n\n")[0]
    assert waiting.startswith("1)\n- Example Joiner: ONB-038")


def test_readiness_goes_the_working_day_before_joining(db, planner, joiner):
    assert not build(db, planner, "readiness", date(2026, 12, 31)).due
    r = build(db, planner, "readiness", date(2027, 1, 1))  # Friday before Monday 4 Jan
    assert r.due and r.subject == "First-day readiness for Mon 04 Jan: 4 red"
    assert "- Training plan ready: RED (not started) [ONB-007]" in r.body
    done(db, joiner, "ONB-015")
    r = build(db, planner, "readiness", date(2027, 1, 1))
    assert "- Laptop sent: GREEN [ONB-015]" in r.body
    assert r.subject.endswith("3 red")


def test_weekly_goes_on_monday_with_open_background_checks(db, planner, joiner):
    assert not build(db, planner, "weekly", date(2026, 12, 15)).due
    r = build(db, planner, "weekly", date(2026, 12, 14))
    assert r.due and r.period == "2026-W51"
    assert "- Example Joiner (joins Mon 04 Jan): no result yet" in r.body
    assert "Late steps by person (" in r.body and "- Pratishtha (" in r.body
    service.record_background_check(db, joiner.id, "1AbCdEfGhIjKlMn", "Ok", False, planner, "t")
    r = build(db, planner, "weekly", date(2026, 12, 14))
    assert "result in, waiting for a decision" in r.body


def test_monthly_counts_last_months_steps(db, planner, joiner):
    assert not build(db, planner, "monthly", date(2027, 1, 4)).due
    done(db, joiner, "ONB-001", date(2026, 12, 7))
    r = build(db, planner, "monthly", date(2027, 1, 1))  # first working day of January
    assert r.due and r.period == "2026-12"
    assert r.subject.startswith("Onboarding in December 2026: ")
    assert "Steps done on time: 1 of " in r.body
    assert "- ONB-005 Collect joining details from HR: late 1 time" in r.body
    assert "- Happy: 0\n- Unhappy: 0" in r.body


def test_unknown_report_is_refused(db, planner):
    with pytest.raises(ValueError, match="unknown report"):
        build(db, planner, "hourly", date(2026, 12, 11))


# ---- sending -------------------------------------------------------------------------


def test_report_is_queued_once_per_period(db, planner, joiner):
    r = run_report(db, planner, ON, "daily", at(2026, 12, 11))
    assert r.outcome == "sent" and len(r.outbox_ids) == 1
    row = db.get(Outbox, r.outbox_ids[0])
    assert (row.channel, row.recipient, row.joiner_id) == (
        Channel.EMAIL,
        "pratishtha@bigsteptech.com",
        None,
    )
    assert row.payload["report"] == "daily"
    assert run_report(db, planner, ON, "daily", at(2026, 12, 11, 9, 35)).outcome == "already_sent"
    assert run_report(db, planner, ON, "daily", at(2026, 12, 12)).outcome == "not_due"


def test_monthly_goes_to_three_people(db, planner, joiner):
    r = run_report(db, planner, ON, "monthly", at(2027, 1, 1))
    rows = db.scalars(select(Outbox).where(Outbox.id.in_(r.outbox_ids))).all()
    assert {x.recipient for x in rows} == {
        "shweta@bigsteptech.com",
        "niranjan@bigsteptech.com",
        "vidit@bigsteptech.com",
    }


def test_nothing_without_recipients_or_when_off(db, planner, joiner):
    r = run_report(db, planner, Settings(enabled=True), "daily", at(2026, 12, 11))
    assert (r.outcome, r.unresolved) == ("nobody", ["pratishtha"])
    assert run_report(db, planner, Settings(), "daily", at(2026, 12, 11)).outcome == "disabled"


# ---- routes --------------------------------------------------------------------------


@pytest.fixture
def client(db, planner):
    queue = StubTaskQueue()
    app.dependency_overrides.update(
        {
            get_db: lambda: db,
            get_planner: lambda: planner,
            get_settings: lambda: ON,
            get_task_queue: lambda: queue,
            get_now: lambda: at(2026, 12, 14, 10),
        }
    )
    try:
        yield TestClient(app), queue
    finally:
        app.dependency_overrides.clear()


def test_scheduler_route_sends_and_books_the_message(client, joiner):
    c, queue = client
    r = c.post("/jobs/reports/weekly").json()
    assert (r["outcome"], r["queued"]) == ("sent", 1)
    assert len(queue.tasks) == 1
    assert c.post("/jobs/reports/weekly").json()["outcome"] == "already_sent"
    r = c.post("/jobs/reports/monthly").json()
    assert r["outcome"] == "not_due" and "first working day" in r["why_not"]


def test_preview_route_sends_nothing(client, db, joiner):
    c, _ = client
    r = c.get("/api/reports/readiness", params={"on": "2027-01-01"}).json()
    assert (r["due"], r["to"]) == (True, ["pratishtha", "shweta"])
    assert "Example Joiner, joining Mon 04 Jan 2027" in r["body"]
    assert db.scalars(select(Outbox)).all() == []
    assert c.get("/api/reports/hourly").status_code == 404
