"""Sending one message on one channel (Gmail, Chat, Calendar).

The dispatcher only knows this interface. Real clients come later; they will
post to Chat as the shared HR Assistant app (impersonating its service account,
as the HR agent does) and send mail through domain-wide delegation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Protocol

from ..settings import get_settings


@dataclass(frozen=True)
class Message:
    channel: str  # email | chat | calendar
    recipient: str
    payload: dict[str, Any]
    idempotency_key: str  # real clients pass it on where the API supports it (Chat messageId)


class SendError(Exception):
    """The provider refused or failed; the message was not sent."""


class Sender(Protocol):
    def send(self, message: Message) -> str | None:
        """Send it; return the provider's message id if there is one. Raise on failure."""
        ...


@dataclass
class StubSender:
    """Records instead of sending. `fail_with` makes every send raise (for tests)."""

    sent: list[Message] = field(default_factory=list)
    fail_with: Exception | None = None

    def send(self, message: Message) -> str | None:
        if self.fail_with is not None:
            raise self.fail_with
        self.sent.append(message)
        return f"stub-{len(self.sent)}"


@lru_cache(maxsize=1)
def get_sender() -> Sender:
    """FastAPI dependency."""
    if get_settings().use_stub_clients:
        return StubSender()
    raise RuntimeError("real Gmail/Chat senders are not built yet; set USE_STUB_CLIENTS=true")
