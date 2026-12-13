"""Approvals: Chat card clicks through the 1:1 router, and the dashboard API.

The ONB-038 checklist (16:00 on the joining day) is drafted for Pratishtha; she
approves, holds or rejects it.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from onboarding_orchestrator.approvals import api as approvals_api
from onboarding_orchestrator.clients import StubSender, StubTaskQueue, get_task_queue
from onboarding_orchestrator.clients.chat import body_of
from onboarding_orchestrator.clients.senders import Message
from onboarding_orchestrator.db import (
    Approval,
    Audience,
    Channel,
    Outbox,
    Person,
    TaskInstance,
    get_db,
)
from onboarding_orchestrator.engine import TaskStatus
from onboarding_orchestrator.joiners import service
from onboarding_orchestrator.joiners.api import get_planner
from onboarding_orchestrator.main import app
from onboarding_orchestrator.messaging.actions import run_step, step_at
from onboarding_orchestrator.messaging.dispatcher import dispatch, get_now
from onboarding_orchestrator.messaging.policy import IST
from onboarding_orchestrator.settings import Settings, get_settings

from .test_db import example

ROUTER = "https://connect-orchestrator.example.run.app/chat"
ON = Settings(enabled=True, chat_router_url=ROUTER, allow_unauthenticated_dev=True)
JOINER_EMAIL = "example.joiner@gmail.com"
AT_16 = datetime(2027, 1, 4, 16, 0, tzinfo=IST)


@pytest.fixture
def joiner(db, planner):
    return service.create_joiner(db, example(), planner, "test")


@pytest.fixture
def pratishtha(db):
    p = Person(
        name="Pratishtha",
        email="pratishtha@bigsteptech.com",
        chat_user_id="users/7",
        roles=["pratishtha"],
    )
    db.add(p)
    db.flush()
    return p


@pytest.fixture
def approval(db, planner, joiner, pratishtha) -> Approval:
    t = planner.catalog.get("ONB-038")
    at = int(step_at(t, date(2027, 1, 4)).timestamp())
    assert run_step(db, planner, ON, AT_16, joiner.id, "ONB-038", at).outcome == "ran"
    return db.scalars(select(Approval)).one()


@pytest.fixture
def queue() -> StubTaskQueue:
    return StubTaskQueue()


@pytest.fixture
def client(db, planner, queue):
    app.dependency_overrides.update(
        {
            get_db: lambda: db,
            get_planner: lambda: planner,
            get_settings: lambda: ON,
            get_task_queue: lambda: queue,
            get_now: lambda: datetime(2027, 1, 4, 16, 20, tzinfo=IST),
        }
    )
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def click(
    fn: str, *, user="users/7", email="pratishtha@bigsteptech.com", app_id="onboarding", **params
) -> dict:
    p = {"app": app_id, "fn": fn} | {k: str(v) for k, v in params.items()}
    return {
        "commonEventObject": {"parameters": p},
        "chat": {
            "user": {"name": user, "email": email, "displayName": "Clicker"},
            "buttonClickedPayload": {"message": {"name": "spaces/DM7/messages/m1"}},
        },
    }


def card_title(resp) -> str:
    msg = resp.json()["hostAppDataAction"]["chatDataAction"]["updateMessageAction"]["message"]
    return msg["cardsV2"][0]["card"]["header"]["title"]


def rows(db, part: str) -> list[Outbox]:
    return [r for r in db.scalars(select(Outbox)).all() if part in r.idempotency_key]


def task(db, joiner, code="ONB-038") -> TaskInstance:
    db.expire_all()
    return db.scalars(
        select(TaskInstance).where(
            TaskInstance.joiner_id == joiner.id, TaskInstance.task_code == code
        )
    ).one()


# ---- the review card -------------------------------------------------------------


def test_review_goes_to_pratishtha_as_a_card_with_buttons(db, approval):
    [review] = rows(db, "|ONB-038|review|")
    assert (review.channel, review.recipient) == (Channel.CHAT, "users/7")
    buttons = review.payload["cards"][0]["card"]["sections"][0]["widgets"][-1]["buttonList"]
    by_fn = {}
    for b in buttons["buttons"]:
        action = b["onClick"]["action"]
        assert action["function"] == ROUTER  # clicks go to the shared router
        p = {x["key"]: x["value"] for x in action["parameters"]}
        assert (p["app"], p["approval"]) == ("onboarding", str(approval.id))
        by_fn[p["fn"]] = b["text"]
    assert by_fn == {"ob_approve": "Approve", "ob_hold": "Hold", "ob_reject": "Reject"}
    assert [t["address"] for t in approval.draft["to"]] == [JOINER_EMAIL]


def test_email_reviewer_gets_text_without_a_card(db, planner, joiner):
    settings = Settings(
        enabled=True,
        chat_router_url=ROUTER,
        staff_emails=(("pratishtha", "pratishtha@bigsteptech.com"),),
    )
    at = int(step_at(planner.catalog.get("ONB-038"), date(2027, 1, 4)).timestamp())
    run_step(db, planner, settings, AT_16, joiner.id, "ONB-038", at)
    [review] = rows(db, "|ONB-038|review|")
    assert review.channel == Channel.EMAIL and "cards" not in review.payload
    assert "approval" in review.payload["body"]


def test_chat_message_carries_text_and_card():
    card = [{"cardId": "c", "card": {}}]
    body = body_of(Message("chat", "users/7", {"subject": "S", "body": "B", "cards": card}, "k"))
    assert body == {"text": "*S*\nB", "cardsV2": card}


def test_sent_card_is_remembered_on_the_approval(db, approval):
    db.commit()
    [review] = rows(db, "|ONB-038|review|")
    live = Settings(enabled=True, send_enabled=True, pilot_allowlist=("*",))
    r = dispatch(
        db, review.id, settings=live, sender=StubSender(), queue=StubTaskQueue(), now=AT_16
    )
    assert r.outcome == "sent"
    db.expire_all()
    assert db.get(Approval, approval.id).card_message_id == "stub-1"


# ---- clicks ------------------------------------------------------------------------


def test_approve_sends_the_draft_to_the_joiner(client, db, joiner, approval, queue):
    r = client.post("/chat/actions", json=click("ob_approve", approval=approval.id))
    assert r.status_code == 200
    assert card_title(r) == "Approved by Pratishtha. Sent to Example Joiner."
    [sent] = rows(db, "|ONB-038|approved|")
    assert (sent.recipient, sent.audience, sent.exempt) == (JOINER_EMAIL, Audience.JOINER, True)
    assert sent.payload["subject"] == "Your first-day checklist"
    assert sent.cloud_task_name in queue.tasks
    t = task(db, joiner)
    assert (t.status, t.completed_by) == (TaskStatus.COMPLETED, "Pratishtha")
    a = db.get(Approval, approval.id)
    assert (a.decision, a.decided_by) == ("approve", "Pratishtha")


def test_second_click_changes_nothing(client, db, approval):
    client.post("/chat/actions", json=click("ob_approve", approval=approval.id))
    again = client.post("/chat/actions", json=click("ob_approve", approval=approval.id))
    assert card_title(again) == "Already approved by Pratishtha."
    late_reject = client.post("/chat/actions", json=click("ob_reject", approval=approval.id))
    assert card_title(late_reject) == "Already approved by Pratishtha."
    assert len(rows(db, "|ONB-038|approved|")) == 1


def test_only_the_approver_may_decide(client, db, approval):
    db.add(Person(name="Shweta", email="shweta@bigsteptech.com", roles=["shweta"]))
    db.flush()
    r = client.post(
        "/chat/actions",
        json=click(
            "ob_approve", approval=approval.id, user="users/9", email="shweta@bigsteptech.com"
        ),
    )
    assert card_title(r) == "Only pratishtha can decide on this."
    r = client.post(
        "/chat/actions",
        json=click("ob_approve", approval=approval.id, user="users/99", email="who@x.com"),
    )
    assert card_title(r) == "Only pratishtha can decide on this."
    assert db.get(Approval, approval.id).decision is None
    assert rows(db, "|ONB-038|approved|") == []


def test_hold_then_approve(client, db, joiner, approval):
    r = client.post("/chat/actions", json=click("ob_hold", approval=approval.id))
    assert card_title(r).startswith("On hold (Pratishtha)")
    assert task(db, joiner).status == TaskStatus.WAITING_FOR_APPROVAL
    assert [a["id"] for a in client.get("/api/approvals").json()] == [approval.id]
    client.post("/chat/actions", json=click("ob_approve", approval=approval.id))
    assert client.get("/api/approvals").json() == []
    assert len(rows(db, "|ONB-038|approved|")) == 1


def test_reject_hands_the_task_back(client, db, joiner, approval):
    r = client.post("/chat/actions", json=click("ob_reject", approval=approval.id))
    assert card_title(r).startswith("Rejected by Pratishtha")
    assert task(db, joiner).status == TaskStatus.IN_PROGRESS
    assert rows(db, "|ONB-038|approved|") == []


def test_edit_is_explained_not_done(client, db, approval):
    r = client.post("/chat/actions", json=click("ob_edit", approval=approval.id))
    assert card_title(r) == "Editing comes with the AI agent"
    assert db.get(Approval, approval.id).decision is None


def test_other_apps_clicks_are_ignored(client, approval):
    r = client.post("/chat/actions", json=click("ob_approve", app_id="hr", approval=approval.id))
    assert r.json() == {}
    assert client.post("/chat/actions", json=click("emp_create_confirm")).json() == {}


def test_error_never_reaches_the_router_as_500(client, approval, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(approvals_api, "decide", boom)
    r = client.post("/chat/actions", json=click("ob_approve", approval=approval.id))
    assert r.status_code == 200
    assert card_title(r) == "Something went wrong; please try again"


def test_staff_answer_buttons(client, db, joiner, pratishtha):
    inst = task(db, joiner, "ONB-020")
    r = client.post("/chat/actions", json=click("ob_mismatch", task=inst.id))
    assert card_title(r) == "Answer recorded: mismatch"
    assert task(db, joiner, "ONB-020").outcome == "mismatch"
    r = client.post("/chat/actions", json=click("ob_yes", task=inst.id))
    assert "answers are" in card_title(r)  # yes is not an ONB-020 answer
    done = task(db, joiner, "ONB-030")
    r = client.post("/chat/actions", json=click("ob_done", task=done.id))
    assert card_title(r) == "ONB-030 marked done by Pratishtha"
    assert task(db, joiner, "ONB-030").status == TaskStatus.COMPLETED


def test_unknown_people_cannot_answer(client, db, joiner):
    inst = task(db, joiner, "ONB-020")
    r = client.post(
        "/chat/actions", json=click("ob_match", task=inst.id, user="users/1", email="x@y.com")
    )
    assert card_title(r).startswith("Only BigStep staff")


# ---- auth and the dashboard API ------------------------------------------------------


def test_router_route_needs_the_routers_token(client, approval):
    app.dependency_overrides[get_settings] = lambda: Settings(
        enabled=True, oidc_audiences=("https://orch",), chat_router_callers=("router@x.iam",)
    )
    assert client.post("/chat/actions", json=click("ob_approve")).status_code == 401
    app.dependency_overrides[get_settings] = lambda: Settings(enabled=True)  # not configured
    assert client.post("/chat/actions", json=click("ob_approve")).status_code == 401


def test_dashboard_api_decides(client, db, approval):
    assert (
        client.post("/api/approvals/999999/decision", json={"decision": "approve"}).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/approvals/{approval.id}/decision", json={"decision": "maybe"}
        ).status_code
        == 422
    )
    r = client.post(f"/api/approvals/{approval.id}/decision", json={"decision": "approve"})
    assert (r.status_code, r.json()["outcome"]) == (200, "approved")
    assert r.json()["approval"]["decided_by"] == "dash:hr@bigsteptech.com"
    assert len(rows(db, "|ONB-038|approved|")) == 1
