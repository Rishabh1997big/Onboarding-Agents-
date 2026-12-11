"""Gmail: plain-text mail from the HR mailbox (WORKSPACE_IMPERSONATE_USER)."""

from __future__ import annotations

import base64
import hashlib
from email.message import EmailMessage
from email.utils import formataddr

import requests

from .http import TIMEOUT, HttpSession, check
from .senders import Message, SendError

SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"


def ref_of(key: str) -> str:
    """A stable, opaque reference for an outbox key (the key holds addresses)."""
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def build_mime(message: Message, sender: str, sender_name: str) -> EmailMessage:
    m = EmailMessage()
    m["From"] = formataddr((sender_name, sender))
    m["To"] = message.recipient
    m["Subject"] = message.payload.get("subject") or "BigStep onboarding"
    domain = sender.rsplit("@", 1)[-1]
    # Same outbox row, same Message-ID: a resend shows up as one message in most clients.
    m["Message-ID"] = f"<{ref_of(message.idempotency_key)}@onboarding.{domain}>"
    m["X-Onboarding-Ref"] = ref_of(message.idempotency_key)
    m.set_content(message.payload.get("body") or "")
    return m


class GmailSender:
    def __init__(self, session: HttpSession, sender: str, sender_name: str) -> None:
        self.session, self.sender, self.sender_name = session, sender, sender_name

    def send(self, message: Message) -> str | None:
        raw = base64.urlsafe_b64encode(
            build_mime(message, self.sender, self.sender_name).as_bytes()
        ).decode()
        try:
            resp = self.session.request("POST", SEND_URL, json={"raw": raw}, timeout=TIMEOUT)
        except requests.exceptions.ConnectTimeout as e:  # never reached Gmail: retry
            raise SendError(f"gmail: could not connect: {e}") from e
        # Any other network error may come after Gmail accepted the mail: it propagates,
        # and the dispatcher marks the row failed instead of resending.
        return check(resp, "gmail").get("id")
