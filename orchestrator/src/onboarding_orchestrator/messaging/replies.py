"""Flow F: a joiner writes to the HR Assistant in Chat (docs/ARCHITECTURE.md).

POST /events   Pub/Sub push of Google Workspace Events (OIDC, the invoker account).

1. Only a new Chat message from a person whose Chat id belongs to a joiner is read;
   anything else is acknowledged and ignored.
2. Each message is handled once (job_runs key ``evt|<message name>``), so a Pub/Sub
   redelivery changes nothing.
3. The reply agent gets the message, a few facts and the **intents** it may name: one
   per answer of each open task that asks the joiner a question (``onb_017.yes`` =
   "the laptop arrived: yes"). The model never picks anything else.
4. IN_SCOPE with an offered intent: the task's answer is recorded (the same as the
   joiner pressing the button), and the joiner gets the agent's reply.
   Anything else (no intent, off-topic, injection, agent unavailable): the joiner gets
   the agent's reply or the fixed text, and HR (pratishtha) gets the message to follow up.
5. Every message goes through the outbox, so shadow mode, quiet hours, the daily cap
   and the pilot list apply as to any message to a joiner.

A failure answers 500, so Pub/Sub retries; nothing was committed.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Response, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..catalog.schema import ActionKind, Task
from ..clients import TaskQueue, get_task_queue
from ..clients.agent import AgentClient, ask, get_agent
from ..db import Audience, Channel, JobRun, Joiner, get_db
from ..engine import TaskStatus
from ..joiners import service as joiners
from ..joiners.api import get_planner
from ..joiners.service import Invalid, NotFound, Planner, audit
from ..security import require_oidc
from ..settings import Settings, get_settings
from .dispatcher import get_now
from .outbox import enqueue
from .policy import IST
from .recipients import recipients
from .reminders import schedule_queued

log = logging.getLogger(__name__)
router = APIRouter(tags=["events"])

JOB = "chat_reply"
CREATED = "google.workspace.chat.message.v1.created"
BATCH_CREATED = "google.workspace.chat.message.v1.batchCreated"
HR_ROLE = "pratishtha"
MAX_INTENTS = 20  # the agent's limit
FALLBACK_REPLY = "Thanks for your message. I've passed it to HR, and they will get back to you."
IN_SCOPE = "IN_SCOPE"


@dataclass(frozen=True)
class ChatMessage:
    name: str  # spaces/AAA/messages/BBB: unique, the once-only key
    sender: str  # users/123
    text: str


@dataclass(frozen=True)
class Intent:
    name: str  # onb_017.yes
    task_code: str
    answer: str
    meaning: str


@dataclass(frozen=True)
class Handled:
    outcome: str  # ignored | duplicate | answered | to_hr
    outbox_ids: tuple[int, ...] = ()
    detail: str = ""


# ---- the Pub/Sub envelope ------------------------------------------------------------


def parse_push(body: dict[str, Any]) -> list[ChatMessage]:
    """The Chat messages in one Pub/Sub push; [] for anything that is not a new message
    written by a person."""
    msg = body.get("message") or {}
    attrs = msg.get("attributes") or {}
    kind = attrs.get("ce-type") or attrs.get("type") or ""
    if kind not in (CREATED, BATCH_CREATED):
        return []
    try:
        data = json.loads(base64.b64decode(msg.get("data") or "", validate=True) or b"{}")
    except (binascii.Error, ValueError):
        log.warning("event %s: data is not base64 JSON", msg.get("messageId"))
        return []
    items = [data] if kind == CREATED else list(data.get("messages") or [])
    out = []
    for item in items:
        m = (item or {}).get("message") or {}
        sender = m.get("sender") or {}
        text = (m.get("argumentText") or m.get("text") or "").strip()
        if m.get("name") and sender.get("type") == "HUMAN" and sender.get("name") and text:
            out.append(ChatMessage(m["name"], sender["name"], text))
    return out


# ---- what the joiner may answer ------------------------------------------------------


def _slug(code: str) -> str:
    return code.lower().replace("-", "_")


def _asks_joiner(task: Task) -> tuple[str, ...]:
    """The answers of this task's question to the joiner, if it has one."""
    for a in task.actions:
        if a.kind == ActionKind.QUESTION and "new_joiner" in a.to:
            return a.answers or task.outcomes
    return ()


def offered_intents(j: Joiner, planner: Planner) -> list[Intent]:
    """One intent per answer of each open, applicable task that asks the joiner."""
    out: list[Intent] = []
    for inst in sorted(j.tasks, key=lambda t: t.task_code):
        if not inst.applicable or inst.status == TaskStatus.COMPLETED:
            continue
        task = planner.catalog.get(inst.task_code)
        for answer in _asks_joiner(task):
            out.append(
                Intent(f"{_slug(task.code)}.{answer}", task.code, answer, f"{task.name}: {answer}")
            )
    return out[:MAX_INTENTS]


def _facts(j: Joiner, intents: list[Intent]) -> dict[str, str]:
    facts = {"joining_date": j.doj.isoformat()}
    open_steps = sorted({i.meaning.split(":")[0] for i in intents})
    if open_steps:
        facts["open_questions"] = "; ".join(open_steps)[:300]
    return facts


# ---- handling one message ------------------------------------------------------------


def _claim(s: Session, key: str) -> bool:
    """True the first time this key is seen (also under two deliveries at once)."""
    new = s.execute(
        insert(JobRun)
        .values(job=JOB, period_key=key, status="handled")
        .on_conflict_do_nothing(index_elements=["period_key"])
        .returning(JobRun.id)
    ).scalar_one_or_none()
    return new is not None


def handle_message(
    s: Session,
    m: ChatMessage,
    *,
    planner: Planner,
    settings: Settings,
    agent: AgentClient,
    now: datetime,
) -> Handled:
    """Answer one Chat message. Does not commit."""
    j = s.scalars(select(Joiner).where(Joiner.chat_user_id == m.sender)).first()
    if j is None:
        return Handled("ignored", detail="sender is not a joiner")
    if not _claim(s, f"evt|{m.name}"):
        return Handled("duplicate")

    intents = offered_intents(j, planner)
    out = ask(
        s,
        agent,
        "reply",
        {
            "message": m.text[:2000],
            "joiner_first": (j.name.split() or ["there"])[0][:100],
            "facts": _facts(j, intents),
            "intents": [{"name": i.name, "meaning": i.meaning[:200]} for i in intents],
        },
    )
    scope = (out or {}).get("scope") or "unavailable"
    reply = ((out or {}).get("reply") or "").strip() or FALLBACK_REPLY
    chosen = next((i for i in intents if out and i.name == out.get("intent")), None)

    who = f"chat:{m.sender}"
    recorded = None
    if scope == IN_SCOPE and chosen is not None:
        try:
            joiners.set_task_outcome(s, j.id, chosen.task_code, chosen.answer, planner, who)
            recorded = chosen
        except (NotFound, Invalid) as e:
            log.warning("event %s: could not record %s: %s", m.name, chosen.name, e)

    ids = [_reply_to_joiner(s, j, m, reply, now)]
    if recorded is None:
        ids += _tell_hr(s, j, m, scope, settings, now)
    audit(
        s,
        who,
        "joiner",
        j.id,
        "chat_message_answered",
        {
            "message": m.name,
            "scope": scope,
            "intent": recorded.name if recorded else None,
            "to_hr": recorded is None,
        },
    )
    ids = [i for i in ids if i is not None]
    return Handled(
        "answered" if recorded else "to_hr", tuple(ids), recorded.name if recorded else scope
    )


def _reply_to_joiner(s: Session, j: Joiner, m: ChatMessage, text: str, now: datetime) -> int | None:
    row = enqueue(
        s,
        key=f"j{j.id}|chat-reply|{m.name}",
        channel=Channel.CHAT,
        audience=Audience.JOINER,
        recipient=m.sender,
        payload={"subject": "", "body": text, "kind": "chat_reply"},
        send_after=now,
        actor="agent:reply",
        joiner_id=j.id,
    )
    return row.id if row else None


def _tell_hr(
    s: Session, j: Joiner, m: ChatMessage, scope: str, settings: Settings, now: datetime
) -> list[int | None]:
    why = {
        "OUT_OF_SCOPE": "not about onboarding",
        "PROMPT_INJECTION": "looked like an attempt to misuse the assistant",
        "unavailable": "the assistant could not answer",
    }.get(scope, "needs a person to answer")
    subject = f"{j.name} wrote to the HR Assistant"
    body = f"{j.name} (joining {j.doj:%d %b %Y}) wrote in Chat ({why}):\n\n{m.text[:2000]}"
    ids: list[int | None] = []
    for rc in recipients(s, j, HR_ROLE, now.astimezone(IST).date(), settings):
        row = enqueue(
            s,
            key=f"j{j.id}|chat-reply-hr|{m.name}|{rc.address.lower()}",
            channel=rc.channel,
            audience=rc.audience,
            recipient=rc.address,
            payload={"subject": subject, "body": body, "kind": "chat_reply_hr"},
            send_after=now,
            actor="agent:reply",
            joiner_id=j.id,
        )
        ids.append(row.id if row else None)
    if not ids:
        log.warning("event %s: nobody has the %s role to follow up", m.name, HR_ROLE)
    return ids


# ---- route ---------------------------------------------------------------------------


@router.post(
    "/events", dependencies=[Depends(require_oidc)], status_code=status.HTTP_204_NO_CONTENT
)
def events(
    body: Annotated[dict[str, Any], Body()],
    s: Session = Depends(get_db),
    planner: Planner = Depends(get_planner),
    settings: Settings = Depends(get_settings),
    queue: TaskQueue = Depends(get_task_queue),
    now: datetime = Depends(get_now),
) -> Response:
    """204 = handled or not ours (Pub/Sub stops); an error is a 500 and Pub/Sub retries."""
    agent = get_agent()
    ids: list[int] = []
    for m in parse_push(body):
        r = handle_message(s, m, planner=planner, settings=settings, agent=agent, now=now)
        log.info("event %s: %s %s", m.name, r.outcome, r.detail)
        ids.extend(r.outbox_ids)
    s.commit()
    schedule_queued(s, queue, ids)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
