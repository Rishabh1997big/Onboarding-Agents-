"""The orchestrator's use of the agent service: drafts and report summaries, with the
fixed text whenever the agent is off, says no or cannot be reached."""

from __future__ import annotations

from datetime import date, datetime

import pytest
import requests
from sqlalchemy import select

from onboarding_orchestrator.clients import agent as agent_mod
from onboarding_orchestrator.clients.agent import HttpAgent, NoAgent, ask
from onboarding_orchestrator.db import AiCall, Approval, Outbox
from onboarding_orchestrator.messaging import actions
from onboarding_orchestrator.messaging.actions import run_step, step_at
from onboarding_orchestrator.messaging.policy import IST
from onboarding_orchestrator.reports import send
from onboarding_orchestrator.reports.send import run_report

from .test_approvals import ON, joiner, pratishtha  # noqa: F401 - fixtures
from .test_reports import ON as REPORTS_ON

AT_16 = datetime(2027, 1, 4, 16, 0, tzinfo=IST)


class FakeAgent:
    def __init__(self, answer):
        self.answer = answer
        self.calls: list[tuple[str, dict]] = []

    def invoke(self, agent, data):
        self.calls.append((agent, data))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def use(monkeypatch, fake):
    monkeypatch.setattr(actions, "get_agent", lambda: fake)
    monkeypatch.setattr(send, "get_agent", lambda: fake)
    return fake


def draft_038(db, planner, joiner):  # noqa: F811
    t = planner.catalog.get("ONB-038")
    at = int(step_at(t, date(2027, 1, 4)).timestamp())
    assert run_step(db, planner, ON, AT_16, joiner.id, "ONB-038", at).outcome == "ran"
    return db.scalars(select(Approval)).one()


def test_agent_rewords_the_draft_the_approver_sees(db, planner, joiner, pratishtha, monkeypatch):  # noqa: F811
    better = {"scope": "IN_SCOPE", "subject": "Your day-one checklist", "body": "Hi Example!"}
    fake = use(monkeypatch, FakeAgent({"ok": True, "output": better, "scope": "IN_SCOPE"}))
    a = draft_038(db, planner, joiner)
    assert (a.draft["subject"], a.draft["written_by"]) == ("Your day-one checklist", "agent")
    assert a.draft["template"]["subject"] == "Your first-day checklist"
    agent, data = fake.calls[0]
    assert (agent, data["task_code"], data["facts"]["joiner_first"]) == (
        "drafter",
        "ONB-038",
        "Example",
    )
    [call] = db.scalars(select(AiCall)).all()
    assert (call.agent, call.valid, call.scope) == ("drafter", True, "IN_SCOPE")
    assert len(call.input_hash) == 64


@pytest.mark.parametrize(
    "answer",
    [
        {"ok": False, "reason": "links changed", "output": None},
        None,  # unreachable
        RuntimeError("boom"),
    ],
)
def test_template_text_is_kept_when_the_agent_says_no(
    db,
    planner,
    joiner,
    pratishtha,
    monkeypatch,
    answer,  # noqa: F811
):
    use(monkeypatch, FakeAgent(answer))
    a = draft_038(db, planner, joiner)
    assert (a.draft["subject"], a.draft["written_by"]) == ("Your first-day checklist", "template")
    [call] = db.scalars(select(AiCall)).all()
    assert call.valid is False and call.output["reason"]


def test_no_agent_means_no_call_and_no_log(db, planner, joiner, pratishtha, monkeypatch):  # noqa: F811
    use(monkeypatch, NoAgent())
    a = draft_038(db, planner, joiner)
    assert a.draft["written_by"] == "template"
    assert db.scalars(select(AiCall)).all() == []


def test_report_gets_a_summary_on_top(db, planner, joiner, monkeypatch):  # noqa: F811
    out = {"scope": "IN_SCOPE", "headline": "5 steps are late", "body": "Chase ONB-005 first."}
    use(monkeypatch, FakeAgent({"ok": True, "output": out}))
    r = run_report(db, planner, REPORTS_ON, "daily", datetime(2026, 12, 11, 9, 30, tzinfo=IST))
    body = db.get(Outbox, r.outbox_ids[0]).payload["body"]
    assert body.startswith("5 steps are late\nChase ONB-005 first.\n\n---\n\nDaily summary,")


def test_report_goes_as_built_without_the_agent(db, planner, joiner, monkeypatch):  # noqa: F811
    use(monkeypatch, FakeAgent({"ok": False, "reason": "numbers not in the report"}))
    r = run_report(db, planner, REPORTS_ON, "daily", datetime(2026, 12, 11, 9, 30, tzinfo=IST))
    assert db.get(Outbox, r.outbox_ids[0]).payload["body"].startswith("Daily summary,")


def test_http_agent_sends_a_token_and_falls_back_on_errors(monkeypatch):
    sent = {}

    class Resp:
        status_code = 200

        def json(self):
            return {"ok": True, "output": {"x": 1}}

    def post(url, json, headers, timeout):
        sent.update(url=url, json=json, headers=headers)
        return Resp()

    monkeypatch.setattr(requests, "post", post)
    client = HttpAgent("https://agent.example/", "https://agent.example")
    monkeypatch.setattr(client, "_token", lambda: "tok")
    assert client.invoke("summarizer", {"a": 1}) == {"ok": True, "output": {"x": 1}}
    assert sent == {
        "url": "https://agent.example/invoke",
        "json": {"agent": "summarizer", "input": {"a": 1}},
        "headers": {"Authorization": "Bearer tok"},
    }
    Resp.status_code = 401
    assert client.invoke("summarizer", {}) is None

    def down(*a, **k):
        raise requests.exceptions.ConnectionError("down")

    monkeypatch.setattr(requests, "post", down)
    assert client.invoke("summarizer", {}) is None


def test_agent_is_off_without_a_url(monkeypatch, db):
    agent_mod.get_agent.cache_clear()
    try:
        assert isinstance(agent_mod.get_agent(), NoAgent)
        assert ask(db, agent_mod.get_agent(), "drafter", {}) is None
    finally:
        agent_mod.get_agent.cache_clear()
