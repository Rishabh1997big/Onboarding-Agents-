"""Deciding on an approval, from a Chat button or the API.

- approve: the agent's draft goes to the joiner (outbox), the task is completed.
- hold:    nothing is sent; the task keeps waiting and can still be approved or rejected.
- reject:  nothing is sent; the task goes back to in_progress for a person to do by hand.

approve and reject are final: a second click is answered with the decision already made.
In Chat only a person holding the approver role (e.g. pratishtha) may decide.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..db import Approval, Audience, Channel, Joiner, JoinerStatus, Person, TaskInstance
from ..engine import TaskStatus
from ..joiners.service import Planner, audit
from ..messaging.outbox import enqueue
from ..messaging.policy import IST

FINAL = frozenset({"approve", "reject"})
DECISIONS = frozenset({"approve", "hold", "reject"})


@dataclass(frozen=True)
class Actor:
    """Who decides. From Chat: the clicker's email and users/<id>. From the API: label only."""

    label: str
    email: str = ""
    chat_user: str = ""
    check_role: bool = True  # False for the API until dashboard sign-in (step 5)


@dataclass
class Decision:
    outcome: str  # approved | held | rejected | already | not_allowed | not_found | inactive
    message: str
    approval: Approval | None = None
    outbox_ids: list[int] = field(default_factory=list)


def find_person(s: Session, actor: Actor) -> Person | None:
    conds = []
    if actor.email:
        conds.append(func.lower(Person.email) == actor.email.lower())
    if actor.chat_user:
        conds.append(Person.chat_user_id == actor.chat_user)
    if not conds:
        return None
    return s.scalar(select(Person).where(or_(*conds)).order_by(Person.id))


def decide(
    s: Session, approval_id: int, decision: str, actor: Actor, planner: Planner, now: datetime
) -> Decision:
    """Apply a decision. Does not commit."""
    if decision not in DECISIONS:
        raise ValueError(f"decision must be one of {sorted(DECISIONS)}")
    a = s.get(Approval, approval_id, with_for_update=True)
    if a is None:
        return Decision("not_found", "This approval no longer exists.")
    inst = s.get(TaskInstance, a.task_instance_id)
    j = s.get(Joiner, inst.joiner_id)
    task = planner.catalog.get(inst.task_code)
    if a.decision in FINAL:
        return Decision("already", f"Already {_past(a.decision)} by {a.decided_by}.", a)

    who = actor.label
    if actor.check_role:
        role = (a.draft or {}).get("approver_role") or (task.approver or ("",))[0]
        person = find_person(s, actor)
        if person is None or role not in (person.roles or []):
            return Decision("not_allowed", f"Only {role} can decide on this.", a)
        who = person.name
    if j.status != JoinerStatus.ACTIVE:
        return Decision("inactive", f"{j.name} is no longer an active joiner.", a)
    if a.decision == decision:
        return Decision("already", f"Already {_past(decision)} by {a.decided_by}.", a)

    a.decision, a.decided_by, a.decided_at = decision, who, now
    ids: list[int] = []
    if decision == "approve":
        ids = _send_draft(s, a, inst, j, task, now)
        inst.status = TaskStatus.COMPLETED
        inst.completed_on = now.astimezone(IST).date()
        inst.completed_at = now
        inst.completed_by = who
    elif decision == "reject":
        inst.status = TaskStatus.IN_PROGRESS
    audit(
        s,
        f"chat:{actor.email}" if actor.email else actor.label,
        "approval",
        a.id,
        decision,
        {"joiner_id": j.id, "code": task.code, "by": who, "outbox": ids},
    )
    msgs = {
        "approve": f"Approved by {who}. Sent to {j.name}.",
        "hold": f"On hold ({who}). Nothing sent yet; you can still approve or reject.",
        "reject": f"Rejected by {who}. Nothing sent; {task.code} is back with a person.",
    }
    return Decision(_past(decision), msgs[decision], a, ids)


def _send_draft(s, a: Approval, inst: TaskInstance, j: Joiner, task, now) -> list[int]:
    draft = a.draft or {}
    ids = []
    for address in draft.get("to") or []:
        row = enqueue(
            s,
            key=f"j{j.id}|{task.code}|approved|{a.id}|{address.lower()}",
            channel=Channel.EMAIL,
            audience=Audience.JOINER,
            recipient=address,
            payload={
                "subject": draft.get("subject", task.name),
                "body": draft.get("body", ""),
                "task": task.code,
                "kind": "approved",
                "approval_id": a.id,
            },
            send_after=now,
            actor="approvals",
            joiner_id=j.id,
            task_instance_id=inst.id,
            exempt=task.timing.time is not None,  # a fixed-time day-one step
        )
        if row is not None:
            ids.append(row.id)
    return ids


def _past(decision: str) -> str:
    return {"approve": "approved", "hold": "held", "reject": "rejected"}[decision]


def pending(s: Session) -> list[Approval]:
    return list(
        s.scalars(
            select(Approval)
            .where(or_(Approval.decision.is_(None), Approval.decision == "hold"))
            .order_by(Approval.created_at, Approval.id)
        )
    )
