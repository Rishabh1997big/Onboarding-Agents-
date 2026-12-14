"""@mentions forwarded by the shared router: POST /chat/peer (assumed contract, OA-12)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from onboarding_orchestrator.db import Audience, Channel, get_db
from onboarding_orchestrator.engine import TaskStatus
from onboarding_orchestrator.joiners.api import get_planner
from onboarding_orchestrator.main import app
from onboarding_orchestrator.messaging import peer
from onboarding_orchestrator.settings import Settings, get_settings

from .test_agent_client import FakeAgent
from .test_replies import (  # noqa: F401
    JOINER_CHAT,
    client,
    joiner,
    laptop,
    outbox,
    pratishtha,
    push,
)


def agent_says(monkeypatch, **output) -> FakeAgent:
    out = {"scope": "IN_SCOPE", "intent": "", "reply": "Great, thanks!"} | output
    fake = FakeAgent({"ok": True, "output": out})
    monkeypatch.setattr(peer, "get_agent", lambda: fake)
    return fake


def addon(text: str, *, sender=JOINER_CHAT, name="spaces/TEAM/messages/p1", **more) -> dict:
    """The raw add-on event, as the router gets it."""
    message = {
        "name": name,
        "text": f"@HR Assistant {text}",
        "argumentText": text,
        "sender": {"name": sender, "type": "HUMAN"},
        "space": {"name": "spaces/TEAM"},
    }
    return {"chat": {"user": {"name": sender}, "messagePayload": {"message": message}}} | more


def test_an_answer_through_the_router_closes_the_task(client, db, joiner, pratishtha, monkeypatch):  # noqa: F811
    fake = agent_says(monkeypatch, intent="onb_017.yes", reply="Glad it arrived!")
    r = client.post("/chat/peer", json=addon("my laptop came", app="onboarding"))
    assert (r.status_code, r.json()) == (200, {})
    assert fake.calls[0][1]["message"] == "my laptop came"  # without the @mention
    t = laptop(db, joiner)
    assert (t.outcome, t.status) == ("yes", TaskStatus.COMPLETED)
    [row] = outbox(db)
    assert (row.channel, row.audience, row.recipient) == (
        Channel.CHAT,
        Audience.JOINER,
        JOINER_CHAT,
    )
    assert row.payload["body"] == "Glad it arrived!"


def test_chat_app_event_shape_is_read_too(client, db, joiner, pratishtha, monkeypatch):  # noqa: F811
    agent_says(monkeypatch, intent="onb_017.no", reply="Sorry, I've told IT.")
    event = {
        "type": "MESSAGE",
        "message": {
            "name": "spaces/DM1/messages/x1",
            "text": "no laptop yet",
            "sender": {"name": JOINER_CHAT, "type": "HUMAN"},
        },
    }
    assert client.post("/chat/peer", json=event).status_code == 200
    assert laptop(db, joiner).outcome == "no"


def test_the_same_message_by_router_and_events_is_answered_once(
    client,
    db,
    joiner,
    pratishtha,
    monkeypatch,  # noqa: F811
):
    from onboarding_orchestrator.messaging import replies

    fake = agent_says(monkeypatch, intent="onb_017.yes")
    monkeypatch.setattr(replies, "get_agent", lambda: fake)
    name = "spaces/DM1/messages/m1"
    client.post("/chat/peer", json=addon("yes it came", name=name))
    client.post("/events", json=push("yes it came", name=name))
    client.post("/chat/peer", json=addon("yes it came", name=name))
    assert len(fake.calls) == 1
    assert len(outbox(db)) == 1


@pytest.mark.parametrize(
    "event",
    [
        addon("hi", app="gifting"),  # another app's message
        addon("hi", sender="users/999"),  # not a joiner
        addon(""),  # nothing to answer
        {
            "chat": {
                "messagePayload": {
                    "message": {
                        "name": "m",
                        "text": "hi",
                        "sender": {"name": "users/1", "type": "BOT"},
                    }
                }
            }
        },
        {},
    ],
)
def test_not_ours_is_acknowledged_and_ignored(client, db, joiner, monkeypatch, event):  # noqa: F811
    fake = agent_says(monkeypatch)
    r = client.post("/chat/peer", json=event)
    assert (r.status_code, r.json()) == (200, {})
    assert fake.calls == [] and outbox(db) == []


def test_a_failure_never_answers_500(client, db, joiner, monkeypatch):  # noqa: F811
    def boom(*a, **k):
        raise RuntimeError("database went away")

    monkeypatch.setattr(peer, "handle_message", boom)
    r = client.post("/chat/peer", json=addon("hello"))
    assert (r.status_code, r.json()) == (200, {})


def test_only_the_router_may_call(db, planner):
    app.dependency_overrides.update(
        {get_db: lambda: db, get_planner: lambda: planner, get_settings: lambda: Settings()}
    )
    try:
        assert TestClient(app).post("/chat/peer", json=addon("hi")).status_code == 401
    finally:
        app.dependency_overrides.clear()
