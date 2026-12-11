"""/api/people and joiner assignments, over HTTP on the rolled-back test database."""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from onboarding_orchestrator.clients import StubTaskQueue
from onboarding_orchestrator.db import Channel, Outbox, get_session
from onboarding_orchestrator.joiners.api import get_planner
from onboarding_orchestrator.main import app
from onboarding_orchestrator.messaging.policy import IST
from onboarding_orchestrator.messaging.reminders import run_sweep
from onboarding_orchestrator.settings import Settings, get_settings

from .test_joiners_api import EXAMPLE, TODAY

SETTINGS = Settings(enabled=True, staff_emails=(("pratishtha", "pratishtha@bigsteptech.com"),))


@pytest.fixture
def client(db, planner):
    app.dependency_overrides.update(
        {
            get_session: lambda: db,
            get_planner: lambda: planner,
            get_settings: lambda: SETTINGS,
        }
    )
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def person(client, **over) -> dict:
    body = {"name": "Asha Manager", "email": "Asha@BigStepTech.com"} | over
    r = client.post("/api/people", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def joiner(client, **over) -> int:
    r = client.post("/api/joiners", json=EXAMPLE | over, params=TODAY)
    assert r.status_code == 201, r.text
    return r.json()["joiner"]["id"]


# ---- people --------------------------------------------------------------------


def test_create_and_list_people(client):
    p = person(client, roles=["Shweta"], chat_user_id="users/42")
    assert (p["email"], p["roles"], p["channel"]) == ("asha@bigsteptech.com", ["shweta"], "chat")
    assert [x["id"] for x in client.get("/api/people", params={"role": "shweta"}).json()] == [
        p["id"]
    ]
    assert client.get("/api/people", params={"role": "vidit"}).json() == []


@pytest.mark.parametrize(
    ("roles", "error"),
    [(["ceo"], "unknown roles"), (["manager"], "set on each joiner"), (["new_joiner"], "unknown")],
)
def test_rejects_bad_roles(client, roles, error):
    r = client.post("/api/people", json={"name": "X", "email": "x@b.com", "roles": roles})
    assert r.status_code == 422 and error in r.text


def test_email_and_chat_id_are_unique(client):
    person(client, chat_user_id="users/1")
    assert (
        client.post("/api/people", json={"name": "Y", "email": "asha@bigsteptech.com"}).status_code
        == 409
    )
    r = client.post(
        "/api/people", json={"name": "Y", "email": "y@b.com", "chat_user_id": "users/1"}
    )
    assert r.status_code == 409


def test_update_person(client):
    p = person(client)
    r = client.patch(
        f"/api/people/{p['id']}", json={"roles": ["pratishtha"], "chat_user_id": "users/9"}
    )
    assert r.status_code == 200 and r.json()["roles"] == ["pratishtha"]
    assert client.patch(f"/api/people/{p['id']}", json={"roles": None}).status_code == 422
    r = client.patch(f"/api/people/{p['id']}", json={"chat_user_id": None})
    assert r.json()["channel"] == "email"
    assert client.patch("/api/people/999999", json={"name": "Z"}).status_code == 404


# ---- assigning people to a joiner ---------------------------------------------


def test_joiner_needs_existing_people(client):
    r = client.post("/api/joiners", json=EXAMPLE | {"manager_id": 999999}, params=TODAY)
    assert r.status_code == 422 and "manager_id 999999" in r.text


def test_assign_on_create_and_update(client):
    boss, mentor = person(client), person(client, name="Ravi", email="ravi@bigsteptech.com")
    jid = joiner(client, manager_id=boss["id"])
    r = client.patch(f"/api/joiners/{jid}", json={"mentor_id": mentor["id"]}, params=TODAY)
    assert r.status_code == 200
    assert (r.json()["joiner"]["manager_id"], r.json()["joiner"]["mentor_id"]) == (
        boss["id"],
        mentor["id"],
    )
    assert client.get(f"/api/people/{boss['id']}").json()["joiners"] == [
        {"id": jid, "name": EXAMPLE["name"], "doj": EXAMPLE["doj"], "as": ["manager"]}
    ]
    events = [a["event"] for a in client.get(f"/api/joiners/{jid}/audit").json()]
    assert "updated" in events


def test_coverage_shows_missing_roles_until_filled(client):
    jid = joiner(client)
    before = client.get(f"/api/joiners/{jid}/people").json()
    assert {"manager", "mentor", "recruiter", "shweta"} <= set(before["missing"])
    assert "pratishtha" not in before["missing"]  # from EMAIL_PRATISHTHA
    pr = next(r for r in before["roles"] if r["role"] == "pratishtha")
    assert (pr["source"], pr["recipients"]) == ("env", ["pratishtha@bigsteptech.com"])
    assert "new_joiner" not in {r["role"] for r in before["roles"]}

    boss = person(client)
    person(client, name="Shweta", email="shweta@bigsteptech.com", roles=["shweta"])
    client.patch(f"/api/joiners/{jid}", json={"manager_id": boss["id"]}, params=TODAY)
    after = client.get(f"/api/joiners/{jid}/people").json()
    assert "manager" not in after["missing"] and "shweta" not in after["missing"]
    m = next(r for r in after["roles"] if r["role"] == "manager")
    assert (m["source"], m["recipients"]) == ("joiner", ["asha@bigsteptech.com"])
    assert "ONB-007" in m["tasks"]


def test_assigned_manager_gets_the_sweeps_reminder(client, db, planner):
    boss = person(client)
    jid = joiner(client, manager_id=boss["id"])
    run_sweep(db, planner, SETTINGS, StubTaskQueue(), datetime(2026, 12, 30, 10, 30, tzinfo=IST))
    rows = db.scalars(
        select(Outbox).where(
            Outbox.joiner_id == jid,
            Outbox.idempotency_key.contains("|ONB-007|follow_up:0:days_before_doj|"),
        )
    ).all()
    assert ("asha@bigsteptech.com", Channel.EMAIL) in {(r.recipient, r.channel) for r in rows}
