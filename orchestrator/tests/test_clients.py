"""Real Gmail, Chat and Cloud Tasks clients against a fake HTTP session (no network)."""

from __future__ import annotations

import base64
import email
import json
from datetime import datetime

import pytest
import requests

from onboarding_orchestrator.clients import (
    ChannelSender,
    CloudTasksQueue,
    Message,
    SendError,
    StubSender,
)
from onboarding_orchestrator.clients.chat import ChatSender, message_id
from onboarding_orchestrator.clients.gmail import GmailSender, ref_of
from onboarding_orchestrator.messaging.policy import IST
from onboarding_orchestrator.settings import Settings

KEY = "j1|ONB-002|follow_up:0:days_after_sent|2026-12-08|joiner@gmail.com"


def resp(status: int, body: dict | None = None) -> requests.Response:
    r = requests.Response()
    r.status_code = status
    r._content = json.dumps(body or {}).encode()
    return r


class FakeSession:
    """Answers each call with the next queued response (or raises it)."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls: list[tuple[str, str, dict]] = []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def mail(**payload) -> Message:
    return Message("email", "joiner@gmail.com", {"subject": "Hi", "body": "Welcome"} | payload, KEY)


def chat(user="users/42") -> Message:
    return Message("chat", user, {"subject": "Reminder: X", "body": "Due today."}, KEY)


# ---- Gmail -------------------------------------------------------------------


def test_gmail_sends_plain_mail_from_the_hr_mailbox():
    s = FakeSession(resp(200, {"id": "abc"}))
    assert GmailSender(s, "hr@bigsteptech.com", "BigStep HR").send(mail()) == "abc"
    method, url, kw = s.calls[0]
    assert (method, url.endswith("/users/me/messages/send")) == ("POST", True)
    m = email.message_from_bytes(base64.urlsafe_b64decode(kw["json"]["raw"]))
    assert (m["From"], m["To"], m["Subject"]) == (
        "BigStep HR <hr@bigsteptech.com>",
        "joiner@gmail.com",
        "Hi",
    )
    assert m["Message-ID"] == f"<{ref_of(KEY)}@onboarding.bigsteptech.com>"
    assert "joiner@gmail.com" not in m["X-Onboarding-Ref"]  # the key is not leaked
    assert m.get_payload().strip() == "Welcome"


@pytest.mark.parametrize(
    ("answer", "permanent"),
    [(resp(429), False), (resp(503), False), (resp(400, {"error": {"message": "bad"}}), True)],
)
def test_gmail_errors(answer, permanent):
    with pytest.raises(SendError) as e:
        GmailSender(FakeSession(answer), "hr@b.com", "HR").send(mail())
    assert e.value.permanent is permanent


def test_gmail_connect_timeout_retries_but_read_timeout_is_unclear():
    with pytest.raises(SendError):
        GmailSender(FakeSession(requests.exceptions.ConnectTimeout()), "hr@b.com", "HR").send(
            mail()
        )
    with pytest.raises(requests.exceptions.ReadTimeout):  # may have gone: never resend
        GmailSender(FakeSession(requests.exceptions.ReadTimeout()), "hr@b.com", "HR").send(mail())


# ---- Chat --------------------------------------------------------------------


def test_chat_posts_in_the_apps_dm_with_a_stable_id():
    s = FakeSession(
        resp(200, {"name": "spaces/DM1"}),
        resp(200, {"name": "spaces/DM1/messages/m1"}),
    )
    assert ChatSender(s).send(chat()) == "spaces/DM1/messages/m1"
    (_, find_url, find_kw), (_, post_url, post_kw) = s.calls
    assert find_url.endswith("/spaces:findDirectMessage") and find_kw["params"] == {
        "name": "users/42"
    }
    assert post_url.endswith("/spaces/DM1/messages")
    assert post_kw["params"]["messageId"] == message_id(KEY)
    assert post_kw["json"] == {"text": "*Reminder: X*\nDue today."}


def test_chat_message_id_follows_chats_rules():
    mid = message_id(KEY)
    assert mid.startswith("client-") and len(mid) <= 63
    assert mid == mid.lower() and all(c.isalnum() or c == "-" for c in mid)


def test_chat_repeat_after_timeout_counts_as_sent():
    s = FakeSession(resp(200, {"name": "spaces/DM1"}), resp(409))
    assert ChatSender(s).send(chat()) == f"spaces/DM1/messages/{message_id(KEY)}"


def test_chat_without_the_app_added_fails_for_good():
    with pytest.raises(SendError) as e:
        ChatSender(FakeSession(resp(404))).send(chat())
    assert e.value.permanent and "app not added" in str(e.value)
    with pytest.raises(SendError) as e:
        ChatSender(FakeSession()).send(chat("someone@bigsteptech.com"))
    assert e.value.permanent


def test_chat_network_error_is_retried():
    with pytest.raises(SendError) as e:
        ChatSender(FakeSession(requests.exceptions.ReadTimeout())).send(chat())
    assert not e.value.permanent


def test_channel_sender_routes_and_refuses_unknown_channels():
    email_s, chat_s = StubSender(), StubSender()
    s = ChannelSender({"email": email_s, "chat": chat_s})
    s.send(mail())
    s.send(chat())
    assert (len(email_s.sent), len(chat_s.sent)) == (1, 1)
    with pytest.raises(SendError) as e:
        s.send(Message("calendar", "x", {}, "k"))
    assert e.value.permanent


# ---- Cloud Tasks -------------------------------------------------------------

CT = Settings(
    gcp_project="hr-agents-1",
    orchestrator_url="https://orch.run.app/",
    allowed_callers=("invoker@hr-agents-1.iam.gserviceaccount.com",),
)


def test_cloud_task_carries_an_oidc_token():
    s = FakeSession(resp(200, {}))
    at = datetime(2027, 1, 4, 8, 0, tzinfo=IST)
    assert CloudTasksQueue(s, CT).schedule("run-j1-ONB-016-1", "/tasks/run/1/ONB-016?at=1", at)
    _, url, kw = s.calls[0]
    parent = "projects/hr-agents-1/locations/asia-south1/queues/onboarding"
    assert url == f"https://cloudtasks.googleapis.com/v2/{parent}/tasks"
    task = kw["json"]["task"]
    assert task["name"] == f"{parent}/tasks/run-j1-ONB-016-1"
    assert task["scheduleTime"] == "2027-01-04T02:30:00Z"
    assert task["httpRequest"] == {
        "httpMethod": "POST",
        "url": "https://orch.run.app/tasks/run/1/ONB-016?at=1",
        "oidcToken": {
            "serviceAccountEmail": "invoker@hr-agents-1.iam.gserviceaccount.com",
            "audience": "https://orch.run.app",
        },
    }


def test_cloud_task_name_taken_is_not_an_error():
    assert (
        CloudTasksQueue(FakeSession(resp(409)), CT).schedule("x", "/p", datetime.now(IST)) is False
    )
    with pytest.raises(requests.HTTPError):
        CloudTasksQueue(FakeSession(resp(403)), CT).schedule("x", "/p", datetime.now(IST))


# ---- configuration -------------------------------------------------------------


def test_real_clients_name_missing_settings():
    with pytest.raises(RuntimeError, match="workspace_sa, mail_from, chat_app_sa"):
        Settings(use_stub_clients=False).require("workspace_sa", "mail_from", "chat_app_sa")
