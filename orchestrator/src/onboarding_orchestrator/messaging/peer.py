"""@mentions through the shared router: POST /chat/peer (PEER_MESSAGE_URLS).

When someone @mentions the HR Assistant app, or another agent hands a message over, and
the 1:1 router decides it is for onboarding, the router forwards it here. The message is
then answered exactly like a joiner's direct message to the app (messaging/replies.py,
flow F): once only, through the reply agent, with the reply and any note to HR going
through the outbox (shadow mode, quiet hours, the daily cap and the pilot list apply).

ASSUMED CONTRACT, to confirm with the existing-agents team (OA-12, questions Message 1,
point 3):

  auth      the router's OIDC token (CHAT_ROUTER_SERVICE_ACCOUNT), as for /chat/actions
  body      the raw Chat event, in either shape the router may forward:
              add-on:   {"chat": {"messagePayload": {"message": {...}}}, ...}
              Chat app: {"type": "MESSAGE", "message": {...}}
            plus, optionally, "app": "<CHAT_APP_ID>"; another app's name is refused
  answer    200 {} always: the reply is sent by us through the outbox, not in the answer.
            Never a 500: the router shares one budget for all apps; a failure is logged
            and the same message can be forwarded again (it is handled once only).

A message from someone who is not a joiner is not ours yet (staff questions are a later
step) and is answered with {} and logged.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from ..clients import TaskQueue, get_task_queue
from ..clients.agent import get_agent
from ..db import get_db
from ..joiners.api import get_planner
from ..joiners.service import Planner
from ..security import require_router_oidc
from ..settings import Settings, get_settings
from .dispatcher import get_now
from .reminders import schedule_queued
from .replies import ChatMessage, handle_message

log = logging.getLogger(__name__)
router = APIRouter(tags=["chat"])


def parse_peer(event: dict[str, Any], app_id: str) -> ChatMessage | None:
    """The forwarded message, or None if it is not one we should answer."""
    app = event.get("app")
    if app not in (None, "", app_id):
        log.warning("peer message for app %r ignored", app)
        return None
    chat = event.get("chat") or {}
    m = ((chat.get("messagePayload") or {}).get("message")) or event.get("message") or {}
    sender = m.get("sender") or chat.get("user") or event.get("user") or {}
    # argumentText is the text without the @mention; a bare mention leaves it empty.
    text = (m["argumentText"] if "argumentText" in m else m.get("text") or "").strip()
    if not (m.get("name") and sender.get("name") and text):
        return None
    if sender.get("type") not in (None, "HUMAN"):  # another bot: never answered
        return None
    return ChatMessage(m["name"], sender["name"], text)


@router.post("/chat/peer", dependencies=[Depends(require_router_oidc)])
def chat_peer(
    event: Annotated[dict[str, Any], Body()],
    s: Session = Depends(get_db),
    planner: Planner = Depends(get_planner),
    settings: Settings = Depends(get_settings),
    queue: TaskQueue = Depends(get_task_queue),
    now: datetime = Depends(get_now),
) -> dict[str, Any]:
    m = parse_peer(event, settings.chat_app_id)
    if m is None:
        return {}
    try:
        r = handle_message(s, m, planner=planner, settings=settings, agent=get_agent(), now=now)
        s.commit()
    except Exception:  # noqa: BLE001 - never 500 back into the shared router
        log.exception("peer message %s failed", m.name)
        s.rollback()
        return {}
    log.info("peer message %s: %s %s", m.name, r.outcome, r.detail)
    schedule_queued(s, queue, list(r.outbox_ids))
    return {}
