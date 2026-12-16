"""Deciding on an approval, from a Chat button or the API.

- approve: the agent's draft goes to the joiner (outbox), the task is completed.
- hold:    nothing is sent; the task keeps waiting and can still be approved or rejected.
- reject:  nothing is sent; the task goes back to in_progress for a person to do by hand.

A group draft (one welcome post for everyone joining the same day) lists the other
joiners' task instances in ``draft["group"]``: the decision applies to all of them.

approve and reject are final: a second click is answered with the decision already made.
In Chat only a person holding the approver role (e.g. pratishtha) may decide.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..catalog.schema import DoneWhen
from ..db import Approval, Audience, Channel, Joiner, JoinerStatus, Person, TaskInstance
from ..engine import TaskStatus
from ..joiners.service import Planner, audit, sync_tasks
from ..messaging.outbox import enqueue
from ..messaging.policy import IST
from ..people.roles import JOINER_PEOPLE
from ..settings import Settings
from . import cards

FINAL = frozenset({"approve", "reject"})
DECISIONS = frozenset({"approve", "hold", "reject"})


@dataclass(frozen=True)
class Actor:
    """Who decides. From Chat: the clicker's email and users/<id>. From the API: label only."""

    label: str
    email: str = ""
    chat_user: str = ""
    check_role: bool = True  # False only for the local dev bypass (no real sign-in)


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


def may_act(s: Session, person: Person | None, j: Joiner, roles) -> bool:
    """True if the person holds one of the roles: a fixed role (people.roles) or this
    joiner's manager, mentor ... (joiners.manager_id ...)."""
    if person is None:
        return False
    for role in roles:
        if role in (person.roles or []):
            return True
        col = JOINER_PEOPLE.get(role)
        if col and getattr(j, col) == person.id:
            return True
    return False


def decide(
    s: Session,
    approval_id: int,
    decision: str,
    actor: Actor,
    planner: Planner,
    now: datetime,
    settings: Settings | None = None,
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
    draft = a.draft or {}
    if a.decision in FINAL:
        return Decision("already", f"Already {_past(a.decision)} by {a.decided_by}.", a)

    who = actor.label
    if actor.check_role:
        roles = draft.get("approver_roles") or list(task.approver)
        person = find_person(s, actor)
        if not may_act(s, person, j, roles):
            return Decision("not_allowed", f"Only {' or '.join(roles)} can decide on this.", a)
        who = person.name
    if j.status != JoinerStatus.ACTIVE:
        return Decision("inactive", f"{j.name} is no longer an active joiner.", a)
    if a.decision == decision:
        return Decision("already", f"Already {_past(decision)} by {a.decided_by}.", a)

    a.decision, a.decided_by, a.decided_at = decision, who, now
    ids: list[int] = []
    flags = draft.get("on_approve_set" if decision == "approve" else "on_reject_set") or {}
    if decision == "approve":
        ids = _send_draft(s, a, inst, j, task, now, settings)
        if draft.get("sign") and ids:
            inst.status = TaskStatus.IN_PROGRESS  # done when the recipient presses Signed
        elif task.actions[1:] and task.finish not in (DoneWhen.APPROVED, DoneWhen.SIGNED):
            inst.status = TaskStatus.IN_PROGRESS  # later actions follow (e.g. the invite)
        else:
            inst.status = TaskStatus.COMPLETED
            inst.completed_on = now.astimezone(IST).date()
            inst.completed_at = now
            inst.completed_by = who
    elif decision == "reject" and not flags:
        inst.status = TaskStatus.IN_PROGRESS
    if decision in FINAL:
        _apply_to_group(s, draft, inst)
    if flags and decision != "hold":
        _set_flags(s, j, flags, planner, who)
    audit(
        s,
        f"chat:{actor.email}" if actor.email else actor.label,
        "approval",
        a.id,
        decision,
        {"joiner_id": j.id, "code": task.code, "by": who, "outbox": ids, "set": flags},
    )
    to = ", ".join(sorted({t.get("role", "").replace("_", " ") for t in _to(draft)})) or "nobody"
    msgs = {
        "approve": f"Approved by {who}. Sent to {j.name}."
        if [t for t in _to(draft) if t.get("role") == "new_joiner"]
        else f"Approved by {who}." + (f" Sent to {to}." if ids else ""),
        "hold": f"On hold ({who}). Nothing sent yet; you can still approve or reject.",
        "reject": f"Rejected by {who}. Nothing sent; {task.code} is back with a person."
        if not flags
        else f"Rejected by {who}. Noted.",
    }
    return Decision(_past(decision), msgs[decision], a, ids)


def _apply_to_group(s: Session, draft: dict, inst: TaskInstance) -> None:
    """The other joiners in a group draft get the same result as `inst`."""
    for oid in draft.get("group") or []:
        other = s.get(TaskInstance, oid)
        if other is None or other.id == inst.id or other.status == TaskStatus.COMPLETED:
            continue
        other.status = inst.status
        other.completed_on, other.completed_at = inst.completed_on, inst.completed_at
        other.completed_by = inst.completed_by


def _to(draft: dict) -> list[dict]:
    """Draft recipients; drafts before agent actions stored plain addresses."""
    return [
        t
        if isinstance(t, dict)
        else {"role": "new_joiner", "channel": "email", "audience": "joiner", "address": t}
        for t in draft.get("to") or []
    ]


def _set_flags(s: Session, j: Joiner, flags: dict, planner: Planner, who: str) -> None:
    before = {k: getattr(j, k) for k in flags}
    for k, v in flags.items():
        setattr(j, k, v)
    s.flush()
    audit(
        s,
        f"approval:{who}",
        "joiner",
        j.id,
        "updated",
        {"changed": {k: [before[k], v] for k, v in flags.items()}},
    )
    sync_tasks(s, j, planner)


def _send_draft(s, a: Approval, inst: TaskInstance, j: Joiner, task, now, settings) -> list[int]:
    draft = a.draft or {}
    exempt = draft.get("exempt", task.timing.time is not None)  # a fixed-time day-one step
    router = settings.chat_router_url if settings else ""
    ids = []
    for t in _to(draft):
        channel = Channel(t["channel"])
        payload = {
            "subject": draft.get("subject", task.name),
            "body": draft.get("body", ""),
            "task": task.code,
            "kind": "approved",
            "approval_id": a.id,
        }
        if draft.get("sign") and channel == Channel.CHAT and router:
            payload["cards"] = cards.done_button_card(
                inst.id,
                card_id=f"ob-sign-{a.id}",
                title=payload["subject"],
                text=payload["body"],
                label="Signed",
                router_url=router,
                app_id=settings.chat_app_id,
            )
        row = enqueue(
            s,
            key=f"j{j.id}|{task.code}|approved|{a.id}|{t['address'].lower()}",
            channel=channel,
            audience=Audience(t["audience"]),
            recipient=t["address"],
            payload=payload,
            send_after=now,
            actor="approvals",
            joiner_id=j.id,
            task_instance_id=inst.id,
            exempt=exempt and t["audience"] == Audience.JOINER.value,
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
