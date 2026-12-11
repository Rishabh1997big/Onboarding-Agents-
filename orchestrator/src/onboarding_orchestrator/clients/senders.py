"""Sending one message on one channel (Gmail, Chat, Calendar).

The dispatcher only knows this interface. USE_STUB_CLIENTS=true (the default)
records messages instead of sending; false uses Gmail and Chat (gmail.py, chat.py).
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
    """The provider refused or failed; the message was not sent.

    permanent=True: trying again will not help (bad address, app not added), so the
    dispatcher fails the row at once instead of retrying.
    """

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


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


@dataclass
class ChannelSender:
    """Picks the sender for the message's channel."""

    by_channel: dict[str, Sender]

    def send(self, message: Message) -> str | None:
        sender = self.by_channel.get(message.channel)
        if sender is None:
            raise SendError(f"no sender for channel {message.channel!r} yet", permanent=True)
        return sender.send(message)


@lru_cache(maxsize=1)
def get_sender() -> Sender:
    """FastAPI dependency."""
    settings = get_settings()
    if settings.use_stub_clients:
        return StubSender()
    from . import google_auth as ga
    from .chat import ChatSender
    from .gmail import GmailSender

    settings.require("workspace_sa", "mail_from", "chat_app_sa")
    gmail = GmailSender(
        ga.session(
            ga.delegated_credentials(settings.workspace_sa, settings.mail_from, [ga.GMAIL_SEND])
        ),
        settings.mail_from,
        settings.mail_from_name,
    )
    chat = ChatSender(ga.session(ga.app_credentials(settings.chat_app_sa, [ga.CHAT_BOT])))
    return ChannelSender({"email": gmail, "chat": chat})
