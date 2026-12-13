"""Flow F: a joiner writes in Chat; POST /events (Workspace Events through Pub/Sub)."""

from __future__ import annotations

import base64
import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from onboarding_orchestrator.clients import StubTaskQueue, get_task_queue
from onboarding_orchestrator.db import Audience, Channel, Outbox, Person, TaskInstance, get_db
from onboarding_orchestrator.engine import TaskStatus
from onboarding_orchestrator.joiners import service
from onboarding_orchestrator.joiners.api import get_planner
from onboarding_orchestrator.main import app
from onboarding_orchestrator.messaging import replies
from onboarding_orchestrator.messaging.dispatcher import get_now
from onboarding_orchestrator.messaging.policy import IST
from onboarding_orchestrator.settings import Settings, get_settings

from .test_agent_client import FakeAgent
from .test_db import example

ON = Settings(enabled=True, allow_unauthenticated_dev=True)
JOINER_CHAT = "users/4242"
NOW = datetime(2027, 1, 4, 10, 15, tzinfo=IST)  # day one, after the 9:30 laptop check


@pytest.fixture
def joiner(db, planner):
    j = service.create_joiner(db, example(), planner, "test")
    j.chat_user_id = JOINER_CHAT
    db.flush()
    return j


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
def client(db, planner):
    app.dependency_overrides.update(
        {
            get_db: lambda: db,
            get_planner: lambda: planner,
            get_settings: lambda: ON,
            get_task_queue: lambda: StubTaskQueue(),
            get_now: lambda: NOW,
        }
    )
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def agent_says(monkeypatch, *, scope="IN_SCOPE", intent="", reply="Great, thanks!") -> FakeAgent:
    fake = FakeAgent({"ok": True, "output": {"scope": scope, "intent": intent, "reply": reply}})
    monkeypatch.setattr(replies, "get_agent", lambda: fake)
    return fake


def push(
    text: str,
    *,
    sender=JOINER_CHAT,
    name="spaces/DM1/messages/m1",
    kind=replies.CREATED,
    sender_type="HUMAN",
) -> dict:
    data = {
        "message": {
            "name": name,
            "text": text,
            "sender": {"name": sender, "type": sender_type},
            "space": {"name": "spaces/DM1", "spaceType": "DIRECT_MESSAGE"},
        }
    }
    return {
        "message": {
            "data": base64.b64encode(json.dumps(data).encode()).decode(),
            "attributes": {"ce-type": kind},
            "messageId": "1",
        },
        "subscription": "projects/p/subscriptions/onboarding-chat-events-push",
    }


def outbox(db) -> list[Outbox]:
    return list(db.scalars(select(Outbox).order_by(Outbox.id)))


def laptop(db, joiner) -> TaskInstance:
    db.expire_all()
    return db.scalars(
        select(TaskInstance).where(
            TaskInstance.joiner_id == joiner.id, TaskInstance.task_code == "ONB-017"
        )
    ).one()


def test_answer_closes_the_task_and_replies(client, db, joiner, pratishtha, monkeypatch):
    fake = agent_says(monkeypatch, intent="onb_017.yes", reply="Great, glad the laptop is there!")
    r = client.post("/events", json=push("yes the laptop came this morning"))
    assert r.status_code == 204

    agent, data = fake.calls[0]
    assert agent == "reply"
    assert {"name": "onb_017.yes", "meaning": "Check the laptop has arrived: yes"} in data[
        "intents"
    ]
    assert data["joiner_first"] == joiner.name.split()[0]

    t = laptop(db, joiner)
    assert (t.outcome, t.status) == ("yes", TaskStatus.COMPLETED)
    assert t.completed_by == f"chat:{JOINER_CHAT}"
    [row] = outbox(db)
    assert (row.channel, row.audience, row.recipient) == (
        Channel.CHAT,
        Audience.JOINER,
        JOINER_CHAT,
    )
    assert row.payload["body"] == "Great, glad the laptop is there!"


def test_a_redelivered_message_changes_nothing(client, db, joiner, pratishtha, monkeypatch):
    fake = agent_says(monkeypatch, intent="onb_017.no", reply="Sorry! I've told IT.")
    assert client.post("/events", json=push("no laptop yet")).status_code == 204
    assert client.post("/events", json=push("no laptop yet")).status_code == 204
    assert len(fake.calls) == 1
    assert len(outbox(db)) == 1
    assert laptop(db, joiner).outcome == "no"


def test_off_topic_gets_the_agents_fixed_text_and_hr_is_told(
    client, db, joiner, pratishtha, monkeypatch
):
    agent_says(monkeypatch, scope="OUT_OF_SCOPE", reply="Thanks for your message. HR will reply.")
    client.post("/events", json=push("what's the cricket score?"))
    assert laptop(db, joiner).outcome is None
    to_joiner, to_hr = outbox(db)
    assert to_joiner.payload["body"] == "Thanks for your message. HR will reply."
    assert to_hr.recipient == "users/7" and to_hr.audience == Audience.STAFF
    assert "not about onboarding" in to_hr.payload["body"]
    assert "cricket score" in to_hr.payload["body"]


def test_an_intent_that_was_not_offered_is_not_acted_on(
    client, db, joiner, pratishtha, monkeypatch
):
    agent_says(monkeypatch, intent="onb_099.yes")
    client.post("/events", json=push("done!"))
    assert laptop(db, joiner).outcome is None
    assert [r.audience for r in outbox(db)] == [Audience.JOINER, Audience.STAFF]


def test_no_agent_sends_the_fallback_and_tells_hr(client, db, joiner, pratishtha):
    # Stub clients: the agent is never called.
    client.post("/events", json=push("when do I get my ID card?"))
    to_joiner, to_hr = outbox(db)
    assert to_joiner.payload["body"] == replies.FALLBACK_REPLY
    assert "could not answer" in to_hr.payload["body"]


def test_completed_tasks_are_not_offered(db, planner, joiner):
    names = {i.name for i in replies.offered_intents(joiner, planner)}
    assert {"onb_017.yes", "onb_017.no"} <= names
    service.set_task_outcome(db, joiner.id, "ONB-017", "yes", planner, "test")
    db.refresh(joiner)
    names = {i.name for i in replies.offered_intents(joiner, planner)}
    assert "onb_017.yes" not in names


@pytest.mark.parametrize(
    "body",
    [
        push("hi", sender="users/999"),  # not a joiner
        push("hi", sender_type="BOT"),  # our own app
        push("hi", kind="google.workspace.chat.message.v1.deleted"),
        {"message": {"data": "not base64!", "attributes": {"ce-type": replies.CREATED}}},
        {},
    ],
)
def test_other_events_are_acknowledged_and_ignored(client, db, joiner, monkeypatch, body):
    fake = agent_says(monkeypatch)
    assert client.post("/events", json=body).status_code == 204
    assert fake.calls == [] and outbox(db) == []


def test_batch_of_messages():
    data = {
        "messages": [
            {
                "message": {
                    "name": "spaces/D/messages/1",
                    "text": "a",
                    "sender": {"name": "users/1", "type": "HUMAN"},
                }
            },
            {
                "message": {
                    "name": "spaces/D/messages/2",
                    "argumentText": " b ",
                    "sender": {"name": "users/1", "type": "HUMAN"},
                }
            },
        ]
    }
    body = {
        "message": {
            "data": base64.b64encode(json.dumps(data).encode()).decode(),
            "attributes": {"ce-type": replies.BATCH_CREATED},
        }
    }
    assert [m.text for m in replies.parse_push(body)] == ["a", "b"]


def test_needs_a_token(db, planner):
    app.dependency_overrides.update(
        {get_db: lambda: db, get_planner: lambda: planner, get_settings: lambda: Settings()}
    )
    try:
        assert TestClient(app).post("/events", json=push("hi")).status_code == 401
    finally:
        app.dependency_overrides.clear()
