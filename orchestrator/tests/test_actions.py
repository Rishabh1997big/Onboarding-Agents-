"""The agent's actions (config/tasks.yaml `actions`, messaging/actions.py) for the
example joiner: offer accepted Mon 7 Dec 2026, joining Mon 4 Jan 2027, office, fresher."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

from onboarding_orchestrator.catalog.schema import Action, ActionKind
from onboarding_orchestrator.clients import StubTaskQueue
from onboarding_orchestrator.db import (
    Approval,
    Channel,
    Outbox,
    Person,
    TaskInstance,
    get_db,
    get_session,
)
from onboarding_orchestrator.engine import TaskStatus
from onboarding_orchestrator.joiners import service
from onboarding_orchestrator.joiners.api import get_planner
from onboarding_orchestrator.joiners.schemas import JoinerUpdate
from onboarding_orchestrator.main import app
from onboarding_orchestrator.messaging import actions
from onboarding_orchestrator.messaging.actions import sweep_actions
from onboarding_orchestrator.messaging.dispatcher import get_now
from onboarding_orchestrator.messaging.policy import IST
from onboarding_orchestrator.messaging.texts import context, get_messages, placeholders
from onboarding_orchestrator.settings import Settings, get_settings

from .test_db import example

STAFF = ("pratishtha", "shweta", "niranjan", "akash", "partap", "vidit", "balram", "payroll")
SPACES = (
    "team_official",
    "cheer_up_souls",
    "ai_updates",
    "recognitions",
    "celebration",
    "vts_team",
    "office_crew",
)
ON = Settings(
    enabled=True,
    staff_emails=tuple((r, f"{r}@bigsteptech.com") for r in STAFF),
    chat_spaces=tuple((k, f"spaces/{k.upper()}") for k in SPACES),
    sheets=(("resource_management", "SHEET-RM"),),
    background_check_folder="FOLDER-BGC",
    dashboard_url="https://hr.example.com",
)
TEXT_KINDS = {
    ActionKind.MESSAGE,
    ActionKind.QUESTION,
    ActionKind.COLLECT,
    ActionKind.DRAFT,
    ActionKind.CALENDAR,
}
EVENT_DATA = {"report_summary", "report_file_id", "concerns", "session_date", "session_time"}


def at(y, m, d, h=10, mi=0) -> datetime:
    return datetime(y, m, d, h, mi, tzinfo=IST)


@pytest.fixture(autouse=True)
def links(monkeypatch):
    """HR has filled in every link."""
    m = get_messages()
    filled = replace(m, links={k: f"https://example.com/{k}" for k in m.links})
    monkeypatch.setattr(actions, "get_messages", lambda: filled)
    return filled


@pytest.fixture
def joiner(db, planner):
    return service.create_joiner(db, example(designation="Software Engineer"), planner, "test")


@pytest.fixture
def people(db) -> dict[str, Person]:
    out = {}
    for name in ("Manish Manager", "Hema Buddy", "Wasim Work"):
        p = Person(name=name, email=f"{name.split()[0].lower()}@bigsteptech.com", phone="98")
        db.add(p)
        out[name.split()[1].lower()] = p
    db.flush()
    return out


def sweep(db, planner, now, settings=ON):
    return sweep_actions(db, planner, settings, StubTaskQueue(), now)


def inst(db, joiner, code) -> TaskInstance:
    db.expire_all()
    return db.scalars(
        select(TaskInstance).where(
            TaskInstance.joiner_id == joiner.id, TaskInstance.task_code == code
        )
    ).one()


def rows(db, joiner, part: str) -> list[Outbox]:
    got = db.scalars(select(Outbox).where(Outbox.joiner_id == joiner.id)).all()
    return [r for r in got if part in r.idempotency_key]


def fill_details(db, planner, joiner, people, **more):
    data = {
        "manager_id": people["manager"].id,
        "hr_buddy_id": people["buddy"].id,
        "work_buddy_id": people["work"].id,
        "laptop_type": "MacBook Air",
        "seat": "B-12",
        "delivery_address": "12 Park Street, Jaipur",
    }
    service.update_joiner(db, joiner.id, JoinerUpdate(**(data | more)), planner, "test")


# ---- the catalog and its texts ------------------------------------------------------


def test_every_pending_task_now_has_actions(planner):
    with_actions = {t.code for t in planner.catalog.active if t.actions}
    reminder_only = {t.code for t in planner.catalog.active if not t.actions}
    assert len(with_actions) == 44
    assert {
        "ONB-003",
        "ONB-026",
        "ONB-037",
        "ONB-052",
        "ONB-054",
        "ONB-058",
        "ONB-062",
    } <= with_actions
    assert "ONB-002" in reminder_only  # the joiner does it; the agent only reminds


def test_every_action_text_exists_and_uses_known_values(db, planner, joiner, links):
    known = set(EVENT_DATA)
    for i in joiner.tasks:
        known |= set(context(db, joiner, planner.catalog.get(i.task_code), i, ON, links))
    problems = []
    for task in planner.catalog.active:
        for a in task.actions:
            if a.kind not in TEXT_KINDS and not a.notify:
                continue
            keys = [actions._template_key(replace_env(links), task, a)] if not a.notify else []
            if a.notify:
                keys.append(f"{task.code}.notify")
            if a.kind == ActionKind.DRAFT and a.shared:
                keys.append(f"{task.code}.group")
            if a.kind == ActionKind.CALENDAR and not a.default_time:
                keys.append("calendar_ask_group" if a.shared else "calendar_ask")
            for key in keys:
                t = links.templates.get(key)
                if not t or not t.get("subject") or not t.get("body"):
                    problems.append(f"{task.code}: no text {key}")
                    continue
                unknown = (placeholders(t["subject"]) | placeholders(t["body"])) - known
                if unknown:
                    problems.append(f"{key}: unknown {sorted(unknown)}")
    assert problems == []


def replace_env(messages):
    """Just enough of an Env for _template_key."""

    class E:
        pass

    e = E()
    e.messages = messages
    return e


@pytest.mark.parametrize(
    ("bad", "error"),
    [
        ({"kind": "collect"}, "fields is required"),
        ({"kind": "message", "sheet": "order"}, "sheet is required for, and only for"),
        ({"kind": "chat_post", "space": "team_official"}, "chat_post needs"),
        ({"kind": "message", "sign": True}, "only go with draft"),
        ({"kind": "draft", "on_approve_set": {"is_vts": True}}, "only is_senior"),
        ({"kind": "message", "to": ["nobody"]}, "unknown action to"),
        ({"kind": "message", "default_time": "16:00"}, "default_time only"),
    ],
)
def test_bad_actions_are_refused(bad, error):
    with pytest.raises(ValidationError, match=error):
        Action(**bad)


# ---- running them -------------------------------------------------------------------


def test_joining_details_are_asked_for_and_the_buddy_intro_waits(db, planner, joiner):
    r = sweep(db, planner, at(2026, 12, 8, 10, 5))
    assert r.ran[f"j{joiner.id} ONB-005"] == "ran"
    got = {(x.recipient, x.channel) for x in rows(db, joiner, "|ONB-005|a0|")}
    assert got == {
        ("pratishtha@bigsteptech.com", Channel.EMAIL),
        ("shweta@bigsteptech.com", Channel.EMAIL),
        ("niranjan@bigsteptech.com", Channel.EMAIL),
    }
    [row] = [x for x in rows(db, joiner, "|ONB-005|") if x.recipient.startswith("prat")]
    assert "https://example.com/joining_details_form" in row.payload["body"]
    assert r.waiting[f"j{joiner.id} ONB-004"] == ["waiting for ONB-005"]
    assert inst(db, joiner, "ONB-005").status == TaskStatus.IN_PROGRESS


def test_filled_details_finish_the_form_and_free_what_waited(db, planner, joiner, people):
    sweep(db, planner, at(2026, 12, 7, 10, 5))
    fill_details(db, planner, joiner, people)
    sweep(db, planner, at(2026, 12, 8, 10, 5))
    assert inst(db, joiner, "ONB-005").status == TaskStatus.COMPLETED
    [intro] = rows(db, joiner, "|ONB-004|a0|")
    assert intro.recipient == "example.joiner@gmail.com"
    assert "Hema Buddy" in intro.payload["body"]
    assert inst(db, joiner, "ONB-004").status == TaskStatus.COMPLETED  # done_when: sent
    [kit] = rows(db, joiner, "|ONB-006|a0|run|akash")
    assert "12 Park Street, Jaipur" in kit.payload["body"]


def test_running_twice_sends_nothing_new(db, planner, joiner):
    first = sweep(db, planner, at(2026, 12, 7, 10, 5))
    again = sweep(db, planner, at(2026, 12, 7, 10, 10))
    assert first.outbox_ids and again.outbox_ids == []


def test_missing_values_wait_and_say_why(db, planner, joiner, links, monkeypatch):
    empty = replace(links, links={k: "" for k in links.links})
    monkeypatch.setattr(actions, "get_messages", lambda: empty)
    r = sweep(db, planner, at(2026, 12, 7, 10, 5))
    assert r.waiting[f"j{joiner.id} ONB-005"] == ["missing link_joining_details_form"]
    assert rows(db, joiner, "|ONB-005|") == []


def test_background_check_result_asks_shweta_and_niranjan(db, planner, joiner):
    sweep(db, planner, at(2026, 12, 9, 10, 5))
    assert rows(db, joiner, "|ONB-003|") == []  # no report yet
    service.record_background_check(
        db, joiner.id, "1AbCdEfGhIjKlMn", "All clear.", False, planner, "test"
    )
    sweep(db, planner, at(2026, 12, 9, 10, 10))
    got = rows(db, joiner, "|ONB-003|a0|")
    assert {x.recipient for x in got} == {"shweta@bigsteptech.com", "niranjan@bigsteptech.com"}
    assert got[0].payload["answers"] == ["approve", "hold", "reject"]
    assert "All clear." in got[0].payload["body"]
    i = inst(db, joiner, "ONB-003")
    assert i.data["report_file_id"] == "1AbCdEfGhIjKlMn" and i.outcome is None


def test_concern_is_an_alert_and_approval_finishes_it(db, planner, joiner):
    service.record_background_check(db, joiner.id, "1AbCdEfGhIjKlMn", "Gap.", True, planner, "t")
    assert inst(db, joiner, "ONB-003").outcome == "concern_found"
    service.set_task_outcome(db, joiner.id, "ONB-003", "hold", planner, "t")
    assert inst(db, joiner, "ONB-003").status != TaskStatus.COMPLETED  # hold is not final
    service.set_task_outcome(db, joiner.id, "ONB-003", "approve", planner, "t")
    assert inst(db, joiner, "ONB-003").status == TaskStatus.COMPLETED


def test_report_is_saved_to_drive_after_approval(db, planner, joiner):
    service.record_background_check(db, joiner.id, "1AbCdEfGhIjKlMn", "Ok.", False, planner, "t")
    sweep(db, planner, at(2026, 12, 9, 10, 5))
    assert rows(db, joiner, "|ONB-058|") == []  # waits for ONB-003
    service.set_task_outcome(db, joiner.id, "ONB-003", "approve", planner, "t")
    sweep(db, planner, at(2026, 12, 9, 10, 10))
    [row] = rows(db, joiner, "|ONB-058|")
    assert (row.channel, row.recipient) == (Channel.DRIVE, "FOLDER-BGC")
    assert row.payload == {
        "file_id": "1AbCdEfGhIjKlMn",
        "name": "Example Joiner - Example Joiner - Background check - 2027-01-04",
        "task": "ONB-058",
    }
    assert inst(db, joiner, "ONB-058").status == TaskStatus.COMPLETED


def test_day_one_spaces_follow_work_mode_and_vts(db, planner, joiner, people):
    fill_details(db, planner, joiner, people, work_email="example@bigsteptech.com")
    r = sweep(db, planner, at(2027, 1, 4, 10, 0))
    assert r.waiting[f"j{joiner.id} ONB-026"] == ["waiting for ONB-010"]  # joining pack
    service.set_task_status(db, joiner.id, "ONB-010", TaskStatus.COMPLETED, None, "test")
    sweep(db, planner, at(2027, 1, 4, 10, 5))
    got = {x.recipient for x in rows(db, joiner, "|ONB-026|")}
    assert got == {
        "spaces/TEAM_OFFICIAL",
        "spaces/CHEER_UP_SOULS",
        "spaces/AI_UPDATES",
        "spaces/RECOGNITIONS",
        "spaces/CELEBRATION",
        "spaces/OFFICE_CREW",  # office joiner; not VTS, so no VTS group
    }
    assert {x.payload["member"] for x in rows(db, joiner, "|ONB-026|")} == {
        "users/example@bigsteptech.com"
    }


def test_birthday_sheet_waits_for_the_birth_date(db, planner, joiner, people):
    settings = replace(ON, sheets=(("anniversary", "S-A"), ("birthday", "S-B"), ("order", "S-O")))
    fill_details(db, planner, joiner, people, work_email="example@bigsteptech.com")
    r = sweep(db, planner, at(2027, 1, 4, 10, 5), settings)
    assert "missing birth_date" in r.waiting[f"j{joiner.id} ONB-036"]
    assert {x.recipient for x in rows(db, joiner, "|ONB-036|")} == {"S-A", "S-O"}
    service.update_joiner(db, joiner.id, JoinerUpdate(birth_date=date(2001, 5, 9)), planner, "test")
    sweep(db, planner, at(2027, 1, 4, 10, 10), settings)
    [bday] = rows(db, joiner, "|ONB-036|a1|")
    assert bday.payload["values"]["birth_date"] == "2001-05-09"
    assert bday.payload["match"] == ["example@bigsteptech.com", "example.joiner@gmail.com"]
    assert inst(db, joiner, "ONB-036").status == TaskStatus.COMPLETED


def test_session_is_asked_for_then_booked(db, planner, joiner):
    # ONB-043 (data security with Balram): ask 3 days ahead, invite once the time is set
    sweep(db, planner, at(2026, 12, 31, 10, 5))
    assert rows(db, joiner, "|ONB-043|") == []  # Friday 1 Jan is 3 days before
    sweep(db, planner, at(2027, 1, 1, 10, 5))
    [ask] = rows(db, joiner, "|ONB-043|a0|ask|")
    assert ask.recipient == "balram@bigsteptech.com"
    r = sweep(db, planner, at(2027, 1, 1, 10, 10))
    assert r.waiting[f"j{joiner.id} ONB-043"] == ["waiting for a session time"]
    service.set_task_session(db, joiner.id, "ONB-043", at(2027, 1, 4, 15), "test")
    sweep(db, planner, at(2027, 1, 1, 11))
    [invite] = rows(db, joiner, "|ONB-043|a0|invite")
    assert invite.channel == Channel.CALENDAR
    assert (invite.payload["start"], invite.payload["end"]) == (
        "2027-01-04T15:00:00+05:30",
        "2027-01-04T16:00:00+05:30",
    )
    assert invite.payload["attendees"] == ["balram@bigsteptech.com", "example.joiner@gmail.com"]
    assert inst(db, joiner, "ONB-043").status == TaskStatus.COMPLETED


def test_senior_coffee_needs_approval_and_marks_the_joiner_senior(db, planner, joiner):
    service.update_joiner(db, joiner.id, JoinerUpdate(is_senior=True), planner, "test")
    sweep(db, planner, at(2027, 1, 4, 10, 5))
    i = inst(db, joiner, "ONB-037")
    assert i.status == TaskStatus.WAITING_FOR_APPROVAL
    assert rows(db, joiner, "|ONB-037|a1|") == []  # the invite waits for the yes
    [a] = db.scalars(select(Approval).where(Approval.task_instance_id == i.id)).all()
    assert a.draft["on_approve_set"] == {"is_senior": True}


# ---- the HTTP routes ----------------------------------------------------------------


@pytest.fixture
def client(db, planner):
    app.dependency_overrides.update(
        {
            get_db: lambda: db,
            get_session: lambda: db,
            get_planner: lambda: planner,
            get_settings: lambda: replace(ON, allow_unauthenticated_dev=True),
            get_now: lambda: at(2026, 12, 7, 10, 5),
        }
    )
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def test_background_check_route(client, db, joiner):
    url = f"/api/joiners/{joiner.id}/background-check"
    r = client.post(url, json={"report_file_id": "1AbCdEfGhIjKlMn", "summary": "Gap in 2023."})
    assert (r.status_code, r.json()["outcome"]) == (200, None)
    r = client.post(
        url, json={"report_file_id": "1AbCdEfGhIjKlMn", "summary": "Gap.", "concerns": True}
    )
    assert r.json()["outcome"] == "concern_found"
    bad = client.post(url, json={"report_file_id": "x", "summary": "s"})
    assert bad.status_code == 422


def test_actions_route_shows_what_waits_and_why(client, joiner):
    r = client.get(f"/api/joiners/{joiner.id}/actions")
    assert r.status_code == 200
    by_code = {(x["code"], x["action"]): x for x in r.json()}
    assert by_code[("ONB-005", 0)]["state"] == "due"
    assert by_code[("ONB-004", 0)]["state"] == "scheduled"  # a day after the offer
    assert by_code[("ONB-003", 0)]["reasons"] == ["waiting for ONB-002"]
    assert by_code[("ONB-016", 0)]["state"] == "scheduled"
    assert client.get("/api/joiners/999999/actions").status_code == 404
