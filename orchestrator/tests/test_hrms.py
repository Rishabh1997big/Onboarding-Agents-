"""HRMS writes (ONB-052, 054, 062): the `hrms` action, the outbox row and the client
(clients/hrms.py, assumed contract until OA-12 is answered)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import pytest
import requests
from pydantic import ValidationError

from onboarding_orchestrator.catalog.schema import Action, ActionKind, HrmsOp
from onboarding_orchestrator.clients import Message, SendError
from onboarding_orchestrator.clients import senders as senders_mod
from onboarding_orchestrator.clients.hrms import HrmsWriter, UnclearResult
from onboarding_orchestrator.db import Channel
from onboarding_orchestrator.engine import TaskStatus
from onboarding_orchestrator.joiners import service
from onboarding_orchestrator.messaging.policy import IST
from onboarding_orchestrator.settings import Settings

from .test_actions import ON, fill_details, inst, joiner, links, people, rows, sweep  # noqa: F401
from .test_clients import FakeSession, resp

HRMS_ON = replace(ON, hrms_base_url="https://hrms.example.com")
BASE = "https://hrms.example.com"
KEY = "j1|ONB-052|0|2027-01-06|example@bigsteptech.com"


def due(db, joiner, code) -> datetime:
    d = inst(db, joiner, code).due_on
    return datetime(d.year, d.month, d.day, 10, 5, tzinfo=IST)


def ready(db, planner, joiner, people):  # noqa: F811
    fill_details(
        db,
        planner,
        joiner,
        people,
        work_email="example@bigsteptech.com",
        department="Engineering",
        emp_code="BS-1001",
    )


# ---- the catalog ----------------------------------------------------------------------


def test_the_three_hrms_steps(planner):
    ops = {
        t.code: [a.op for a in t.actions if a.kind == ActionKind.HRMS]
        for t in planner.catalog.active
        if any(a.kind == ActionKind.HRMS for a in t.actions)
    }
    assert ops == {
        "ONB-052": [HrmsOp.CREATE_EMPLOYEE],
        "ONB-054": [HrmsOp.OPEN_GOALS],
        "ONB-062": [HrmsOp.OPEN_PROBATION_REVIEW],
    }


def test_op_goes_with_hrms_only():
    with pytest.raises(ValidationError):
        Action(kind=ActionKind.HRMS)
    with pytest.raises(ValidationError):
        Action(kind=ActionKind.MESSAGE, op=HrmsOp.OPEN_GOALS)


# ---- planning the write ---------------------------------------------------------------


def test_waits_until_the_hrms_is_configured(db, planner, joiner, people):  # noqa: F811
    ready(db, planner, joiner, people)
    r = sweep(db, planner, due(db, joiner, "ONB-052"))
    assert r.waiting[f"j{joiner.id} ONB-052"] == ["missing HRMS_BASE_URL"]
    assert rows(db, joiner, "|ONB-052|") == []


def test_waits_for_the_joiners_details(db, planner, joiner):  # noqa: F811
    r = sweep(db, planner, due(db, joiner, "ONB-052"), HRMS_ON)
    assert set(r.waiting[f"j{joiner.id} ONB-052"]) == {
        "missing work_email",
        "missing department",
        "missing manager_email",
    }


def test_creates_the_employee_once(db, planner, joiner, people):  # noqa: F811
    ready(db, planner, joiner, people)
    at = due(db, joiner, "ONB-052")
    sweep(db, planner, at, HRMS_ON)
    sweep(db, planner, at.replace(minute=20), HRMS_ON)
    [row] = rows(db, joiner, "|ONB-052|")
    assert (row.channel, row.recipient) == (Channel.HRMS, "example@bigsteptech.com")
    assert row.payload == {
        "op": "create_employee",
        "external_ref": f"onboarding-j{joiner.id}",
        "task": "ONB-052",
        "data": {
            "work_email": "example@bigsteptech.com",
            "emp_code": "BS-1001",
            "manager_email": "manish@bigsteptech.com",
            "name": "Example Joiner",
            "personal_email": "example.joiner@gmail.com",
            "designation": "Software Engineer",
            "department": "Engineering",
            "doj": "2027-01-04",
            "work_mode": "WFO",
        },
    }
    assert inst(db, joiner, "ONB-052").status == TaskStatus.COMPLETED


def test_goals_stay_open_until_hr_marks_them(db, planner, joiner, people):  # noqa: F811
    ready(db, planner, joiner, people)
    service_due = inst(db, joiner, "ONB-054").due_on
    r = sweep(db, planner, due(db, joiner, "ONB-054"), HRMS_ON)
    assert r.waiting[f"j{joiner.id} ONB-054"] == ["waiting for ONB-007"]
    service.set_task_status(db, joiner.id, "ONB-007", TaskStatus.COMPLETED, None, "test")
    sweep(db, planner, due(db, joiner, "ONB-054").replace(minute=20), HRMS_ON)
    [row] = rows(db, joiner, "|ONB-054|")
    assert row.payload["op"] == "open_goals"
    assert row.payload["data"] == {
        "work_email": "example@bigsteptech.com",
        "emp_code": "BS-1001",
        "manager_email": "manish@bigsteptech.com",
        "due_on": service_due.isoformat(),
    }
    assert inst(db, joiner, "ONB-054").status != TaskStatus.COMPLETED


def test_probation_review_goes_with_the_managers_message(db, planner, joiner, people):  # noqa: F811
    ready(db, planner, joiner, people)
    sweep(db, planner, due(db, joiner, "ONB-062"), HRMS_ON)
    got = rows(db, joiner, "|ONB-062|")
    hrms = [r for r in got if r.channel == Channel.HRMS]
    assert len(hrms) == 1 and len(got) > 1  # the message to the manager (and HR) too
    assert hrms[0].payload["op"] == "open_probation_review"
    assert hrms[0].payload["data"]["doj"] == "2027-01-04"


# ---- the client -----------------------------------------------------------------------


def msg(op="create_employee", data=None) -> Message:
    payload = {"op": op, "external_ref": "onboarding-j1", "data": data or {"name": "A"}}
    return Message("hrms", "a@bigsteptech.com", payload, KEY)


def writer(s) -> HrmsWriter:
    return HrmsWriter(s, BASE + "/", "secret-key", "X-Internal-Key")


def test_posts_with_the_key_and_an_idempotency_key():
    s = FakeSession(resp(201, {"id": 77}))
    assert writer(s).send(msg()) == "77"
    [(method, url, kw)] = s.calls
    assert (method, url) == ("POST", BASE + "/internal/onboarding/employees")
    assert kw["headers"] == {"X-Internal-Key": "secret-key", "Idempotency-Key": KEY}
    assert kw["json"] == {"name": "A", "external_ref": "onboarding-j1"}


@pytest.mark.parametrize(
    ("op", "path"),
    [
        ("open_goals", "/internal/onboarding/goals"),
        ("open_probation_review", "/internal/onboarding/probation-reviews"),
    ],
)
def test_each_op_has_its_route(op, path):
    s = FakeSession(resp(200, {"employee_id": "E9"}))
    assert writer(s).send(msg(op)) == "E9"
    assert s.calls[0][1] == BASE + path


def test_already_there_counts_as_done():
    assert writer(FakeSession(resp(409, {"id": 5}))).send(msg()) == "5"
    assert writer(FakeSession(resp(409))).send(msg()) == "exists"


def test_errors():
    with pytest.raises(SendError) as e:
        writer(FakeSession(resp(503))).send(msg())
    assert not e.value.permanent
    with pytest.raises(SendError) as e:
        writer(FakeSession(resp(400))).send(msg())
    assert e.value.permanent
    with pytest.raises(SendError) as e:
        writer(FakeSession()).send(msg(op="fire_everyone"))
    assert e.value.permanent


def test_a_call_that_may_have_gone_through_is_not_retried():
    with pytest.raises(SendError) as e:
        writer(FakeSession(requests.exceptions.ConnectTimeout("no route"))).send(msg())
    assert not e.value.permanent  # never connected: retried
    with pytest.raises(UnclearResult):
        writer(FakeSession(requests.exceptions.ReadTimeout("slow"))).send(msg())


def test_real_sender_needs_the_key_when_the_url_is_set(monkeypatch):
    monkeypatch.setattr(
        senders_mod,
        "get_settings",
        lambda: Settings(
            use_stub_clients=False,
            workspace_sa="sa@p.iam.gserviceaccount.com",
            mail_from="hr@bigsteptech.com",
            chat_app_sa="chat@p.iam.gserviceaccount.com",
            hrms_base_url=BASE,
        ),
    )
    from onboarding_orchestrator.clients import google_auth

    monkeypatch.setattr(google_auth, "delegated_credentials", lambda *a, **k: None)
    monkeypatch.setattr(google_auth, "app_credentials", lambda *a, **k: None)
    monkeypatch.setattr(google_auth, "session", lambda creds: None)
    senders_mod.get_sender.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="hrms_key"):
            senders_mod.get_sender()
    finally:
        senders_mod.get_sender.cache_clear()
