"""Google Chat: a message from the shared HR Assistant app.

The recipient is a Chat user id (people.chat_user_id, `users/123...`), or a space
(`spaces/...`, e.g. the team group for ONB-025, which the app must be in). The app
writes in its existing DM with that person; a person who has never added the app
has no DM and the send fails for good (HR adds the app, or clears chat_user_id
so the person gets email).

Each message has a client-assigned id derived from the outbox key, so a retry of a
send that did go through is answered 409 by Chat and counted as sent.
"""

from __future__ import annotations

import hashlib

import requests

from .http import TIMEOUT, HttpSession, check
from .senders import Message, SendError

API = "https://chat.googleapis.com/v1"


def message_id(key: str) -> str:
    """Chat's rule: starts with `client-`, at most 63 lower-case letters, digits, hyphens."""
    return "client-ob-" + hashlib.sha256(key.encode()).hexdigest()[:40]


def text_of(message: Message) -> str:
    subject = message.payload.get("subject") or ""
    body = message.payload.get("body") or ""
    return f"*{subject}*\n{body}" if subject else body


def body_of(message: Message) -> dict:
    """Text always (it shows in notifications); a card with buttons when there is one."""
    body: dict = {"text": text_of(message)}
    if message.payload.get("cards"):
        body["cardsV2"] = message.payload["cards"]
    return body


class ChatSender:
    def __init__(self, session: HttpSession) -> None:
        self.session = session

    def _call(self, method: str, url: str, **kw) -> requests.Response:
        try:
            return self.session.request(method, url, timeout=TIMEOUT, **kw)
        except requests.exceptions.RequestException as e:
            # Safe to retry: the client message id makes a repeat a 409.
            raise SendError(f"chat: {type(e).__name__}: {e}") from e

    def dm_space(self, user: str) -> str:
        if not user.startswith("users/"):
            raise SendError(f"chat: recipient must be users/<id>, got {user!r}", permanent=True)
        resp = self._call("GET", f"{API}/spaces:findDirectMessage", params={"name": user})
        if resp.status_code == 404:
            raise SendError(
                f"chat: {user} has no DM with the HR Assistant app (app not added)",
                permanent=True,
            )
        return check(resp, "chat findDirectMessage")["name"]

    def send(self, message: Message) -> str | None:
        to = message.recipient
        space = to if to.startswith("spaces/") else self.dm_space(to)
        mid = message_id(message.idempotency_key)
        resp = self._call(
            "POST",
            f"{API}/{space}/messages",
            params={"messageId": mid},
            json=body_of(message),
        )
        if resp.status_code == 409:  # already posted by an earlier try
            return f"{space}/messages/{mid}"
        return check(resp, "chat create").get("name")
