"""/api/joiners over HTTP, on the rolled-back test database."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from onboarding_orchestrator.db import get_session
from onboarding_orchestrator.joiners.api import get_planner
from onboarding_orchestrator.main import app

EXAMPLE = {
    "name": "Example Joiner",
    "personal_email": "example.joiner@gmail.com",
    "offer_accepted_on": "2026-12-07",
    "doj": "2027-01-04",
    "work_mode": "wfo",
    "is_fresher": True,
    "is_senior": False,
}
TODAY = {"today": "2026-12-10"}


@pytest.fixture
def client(db, planner):
    app.dependency_overrides[get_session] = lambda: db
    app.dependency_overrides[get_planner] = lambda: planner
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def joiner_id(client) -> int:
    r = client.post("/api/joiners", json=EXAMPLE, params=TODAY)
    assert r.status_code == 201, r.text
    return r.json()["joiner"]["id"]


def test_create_returns_tracker_dashboard(client):
    body = client.post("/api/joiners", json=EXAMPLE, params=TODAY).json()
    assert body["joiner"]["status"] == "active"
    assert (body["summary"]["applicable"], body["summary"]["overdue"]) == (57, 5)


def test_detail_lists_every_catalog_task(client, joiner_id):
    body = client.get(f"/api/joiners/{joiner_id}", params=TODAY).json()
    tasks = {t["code"]: t for t in body["tasks"]}
    assert len(tasks) == 67
    assert tasks["ONB-001"]["health"] == "overdue"
    assert tasks["ONB-063"]["health"] == "to_be_confirmed"


def test_list_filters_by_status(client, joiner_id):
    assert [j["joiner"]["id"] for j in client.get("/api/joiners").json()] == [joiner_id]
    assert client.get("/api/joiners", params={"status": "withdrawn"}).json() == []


def test_complete_task_then_dashboard_moves(client, joiner_id):
    r = client.put(
        f"/api/joiners/{joiner_id}/tasks/onb-001",
        json={"status": "completed", "completed_on": "2026-12-08"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["completed_by"] == "dash:hr@bigsteptech.com"
    s = client.get(f"/api/joiners/{joiner_id}", params=TODAY).json()["summary"]
    assert (s["completed"], s["overdue"]) == (1, 4)
    events = [a["event"] for a in client.get(f"/api/joiners/{joiner_id}/audit").json()]
    assert events == ["created", "tasks_planned", "status_changed"]


def test_patch_senior_unknown_then_answered(client, joiner_id):
    def onb_037() -> bool:
        tasks = client.patch(f"/api/joiners/{joiner_id}", json=answer).json()["tasks"]
        return next(t for t in tasks if t["code"] == "ONB-037")["applicable"]

    answer = {"is_senior": None}
    assert onb_037() is True
    answer = {"is_senior": False}
    assert onb_037() is False


@pytest.mark.parametrize(
    ("method", "path", "body", "code"),
    [
        ("get", "/api/joiners/999999", None, 404),
        ("put", "/api/joiners/999999/tasks/ONB-001", {"status": "completed"}, 404),
        ("put", "/api/joiners/{id}/tasks/ONB-018", {"status": "completed"}, 422),  # VTS only
        ("patch", "/api/joiners/{id}", {"name": None}, 422),
        ("patch", "/api/joiners/{id}", {"doj": "2026-11-01"}, 422),
        ("patch", "/api/joiners/{id}", {"salary": 1}, 422),
        ("post", "/api/joiners", EXAMPLE, 409),
        ("post", "/api/joiners", EXAMPLE | {"personal_email": "not-an-email"}, 422),
        ("post", "/api/joiners", EXAMPLE | {"doj": "2026-12-01"}, 422),
    ],
)
def test_errors(client, joiner_id, method, path, body, code):
    r = client.request(method, path.format(id=joiner_id), json=body)
    assert r.status_code == code, r.text
