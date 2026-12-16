"""The HR pages (pages.py): joiners, one joiner, approvals. They only show; the buttons
call the JSON API, whose own tests cover the changes."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from onboarding_orchestrator.db import Approval, Joiner, get_session
from onboarding_orchestrator.joiners.api import get_planner
from onboarding_orchestrator.main import app
from onboarding_orchestrator.security.dashboard import Viewer, get_viewer

from .test_joiners_api import EXAMPLE, TODAY

STAFF_VIEWER = Viewer("manish@bigsteptech.com", "Manish", 1, frozenset(), is_hr=False)


@pytest.fixture
def client(db, planner):
    app.dependency_overrides[get_session] = lambda: db
    app.dependency_overrides[get_planner] = lambda: planner
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_session, None)
        app.dependency_overrides.pop(get_planner, None)


@pytest.fixture
def joiner_id(client) -> int:
    body = EXAMPLE | {"designation": "Software Engineer", "department": "Engineering"}
    r = client.post("/api/joiners", json=body, params=TODAY)
    assert r.status_code == 201, r.text
    return r.json()["joiner"]["id"]


def as_staff():
    app.dependency_overrides[get_viewer] = lambda: STAFF_VIEWER


def test_menu_has_the_new_pages(client):
    page = client.get("/").text
    for href in ('href="/joiners"', 'href="/approvals"', 'href="/preview"'):
        assert href in page


def test_joiners_list_shows_each_joiner_with_progress(client, joiner_id):
    r = client.get("/joiners")
    assert r.status_code == 200
    assert f'href="/joiners/{joiner_id}"' in r.text
    assert "Example Joiner" in r.text and "Software Engineer · Engineering" in r.text
    assert "of 57 done" in r.text
    assert 'href="/joiners/new"' in r.text  # HR can add
    assert "No joiners here yet" in client.get("/joiners", params={"status": "withdrawn"}).text


def test_empty_list_and_a_bad_filter(client):
    assert "No joiners here yet" in client.get("/joiners").text
    assert client.get("/joiners", params={"status": "nope"}).status_code == 422


def test_add_joiner_form_posts_to_the_api(client):
    page = client.get("/joiners/new").text
    assert 'data-call="/api/joiners"' in page and 'data-next="/joiners/{id}"' in page
    for name in ("name", "personal_email", "offer_accepted_on", "doj", "work_mode", "manager_id"):
        assert f'name="{name}"' in page


def test_joiner_page_lists_tasks_with_hr_buttons(client, joiner_id):
    page = client.get(f"/joiners/{joiner_id}").text
    assert "<h1>Example Joiner</h1>" in page
    assert "ONB-001" in page and "Mark done" in page
    assert f'data-call="/api/joiners/{joiner_id}/tasks/ONB-001"' in page
    assert f'data-call="/api/joiners/{joiner_id}/tasks/ONB-041/session"' in page  # a session
    assert f'data-call="/api/joiners/{joiner_id}/background-check"' in page  # report form
    assert "Mark withdrawn" in page
    # Not-applicable tasks only with all_tasks
    hidden = client.get(f"/joiners/{joiner_id}").text.count("<tr")
    shown = client.get(f"/joiners/{joiner_id}", params={"all_tasks": "true"}).text.count("<tr")
    assert shown > hidden


def test_done_task_shows_who_did_it_and_undo(client, joiner_id):
    r = client.put(f"/api/joiners/{joiner_id}/tasks/ONB-001", json={"status": "completed"})
    assert r.status_code == 200
    page = client.get(f"/joiners/{joiner_id}").text
    assert "dash:hr@bigsteptech.com" in page and "Undo" in page


def test_staff_who_are_not_hr_see_no_change_buttons(client, joiner_id):
    as_staff()
    page = client.get(f"/joiners/{joiner_id}").text
    assert "Example Joiner" in page and "Mark done" not in page and "Mark withdrawn" not in page
    assert 'href="/joiners/new"' not in client.get("/joiners").text
    assert client.get("/joiners/new").status_code == 403


def test_unknown_joiner_is_404(client):
    assert client.get("/joiners/999999").status_code == 404


def test_names_are_escaped(client):
    body = EXAMPLE | {"name": "<script>alert(1)</script>", "personal_email": "x@gmail.com"}
    jid = client.post("/api/joiners", json=body, params=TODAY).json()["joiner"]["id"]
    for page in (client.get("/joiners").text, client.get(f"/joiners/{jid}").text):
        assert "<script>alert(1)</script>" not in page
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page


def draft(db, joiner_id: int, **extra) -> Approval:
    j = db.get(Joiner, joiner_id)
    inst = next(t for t in j.tasks if t.task_code == "ONB-013")
    a = Approval(
        task_instance_id=inst.id,
        kind="draft",
        draft={
            "subject": "Welcome Example Joiner to BigStep",
            "body": "Please welcome <b>Example</b>!",
            "to": [{"role": "hr_ai_agent", "channel": "chat", "audience": "staff", "address": "x"}],
            "approver_roles": ["pratishtha"],
        }
        | extra,
    )
    db.add(a)
    db.flush()
    return a


def test_approvals_page_shows_the_draft_and_its_buttons(client, db, joiner_id):
    assert "Nothing waiting for approval" in client.get("/approvals").text
    a = draft(db, joiner_id)
    page = client.get("/approvals").text
    assert "Welcome Example Joiner to BigStep" in page
    assert "Please welcome &lt;b&gt;Example&lt;/b&gt;!" in page
    assert "Pratishtha decides" in page
    assert page.count(f'data-call="/api/approvals/{a.id}/decision"') == 3
    assert "draft(s) waiting for approval" in client.get(f"/joiners/{joiner_id}").text


def test_held_and_group_drafts(client, db, joiner_id):
    a = draft(db, joiner_id, group=[1, 2, 3], **{"for": "A, B and C"})
    a.decision = "hold"
    db.flush()
    page = client.get("/approvals").text
    assert "On hold" in page and "One post for 3 joiners" in page and "A, B and C" in page
    assert page.count(f'data-call="/api/approvals/{a.id}/decision"') == 2  # no second Hold


def test_decided_drafts_leave_the_page(client, db, joiner_id):
    a = draft(db, joiner_id)
    a.decision = "approve"
    db.flush()
    assert "Nothing waiting for approval" in client.get("/approvals").text


def test_catalog_has_62_tasks_and_no_placeholder_stage(client):
    page = client.get("/").text
    assert "ONB-062" in page and "ONB-063" not in page
    assert "Unitemized" not in page
