"""People in PostgreSQL; every write is audited, like joiners."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..catalog.schema import PERSON_ROLES, Catalog
from ..db import Joiner, Person
from ..engine import TaskStatus
from ..joiners.service import Conflict, Invalid, NotFound, _flush, audit
from ..messaging.recipients import recipients
from ..settings import Settings
from .roles import JOINER_PEOPLE, NOT_A_STAFF_ROLE
from .schemas import PersonCreate, PersonUpdate


def get_person(s: Session, person_id: int) -> Person:
    p = s.get(Person, person_id)
    if p is None:
        raise NotFound(f"person {person_id} not found")
    return p


def list_people(s: Session, role: str | None = None) -> list[Person]:
    q = select(Person).order_by(Person.name, Person.id)
    if role:
        q = q.where(Person.roles.contains([role]))
    return list(s.scalars(q))


def create_person(s: Session, data: PersonCreate, actor: str) -> Person:
    _check_unique(s, data.email, data.chat_user_id)
    p = Person(**data.model_dump())
    s.add(p)
    _flush(s)
    audit(s, actor, "person", p.id, "created", {"fields": data.model_dump()})
    return p


def update_person(s: Session, person_id: int, patch: PersonUpdate, actor: str) -> Person:
    p = get_person(s, person_id)
    changes = patch.model_dump(exclude_unset=True)
    for k in ("name", "email", "roles"):
        if k in changes and changes[k] is None:
            raise Invalid(
                f"{k} cannot be null" + ("; send [] for no roles" if k == "roles" else "")
            )
    _check_unique(s, changes.get("email"), changes.get("chat_user_id"), exclude=p.id)
    diff = {k: [getattr(p, k), v] for k, v in changes.items() if getattr(p, k) != v}
    for k, v in changes.items():
        setattr(p, k, v)
    _flush(s)
    if diff:
        audit(s, actor, "person", p.id, "updated", {"changed": diff})
    return p


def joiners_of(s: Session, person_id: int) -> list[Joiner]:
    """Joiners this person looks after (as manager, mentor, recruiter ...)."""
    cols = [getattr(Joiner, c) for c in JOINER_PEOPLE.values()]
    q = select(Joiner).where(or_(*[c == person_id for c in cols])).order_by(Joiner.id)
    return list(s.scalars(q))


def _check_unique(
    s: Session, email: str | None, chat_id: str | None, exclude: int | None = None
) -> None:
    if email is not None:
        other = s.scalar(select(Person.id).where(func.lower(Person.email) == email.lower()))
        if other is not None and other != exclude:
            raise Conflict(f"a person with this email already exists (id {other})")
    if chat_id is not None:
        other = s.scalar(select(Person.id).where(Person.chat_user_id == chat_id))
        if other is not None and other != exclude:
            raise Conflict(f"a person with this chat_user_id already exists (id {other})")


def roles_needed(j: Joiner, catalog: Catalog) -> dict[str, list[str]]:
    """Each role the joiner's open, applicable tasks will message, with those tasks.
    Escalation (RULE-02) and follow_up recipients are included."""
    tasks = {t.code: t for t in catalog.active}
    ladder = catalog.rules.escalation
    need: dict[str, list[str]] = {}
    for inst in j.tasks:
        t = tasks.get(inst.task_code)
        if t is None or not inst.applicable or inst.status == TaskStatus.COMPLETED:
            continue
        roles = [t.owner, *t.to, *t.cc, *t.approver]
        for f in t.follow_up:
            roles += f.to
        if inst.due_on is not None:
            for r in (*ladder.on_due, *ladder.one_day_late, *ladder.two_days_late):
                roles.append(t.owner if r == "owner" else r)
        for r in roles:
            if r in PERSON_ROLES and r not in NOT_A_STAFF_ROLE:
                codes = need.setdefault(r, [])
                if t.code not in codes:
                    codes.append(t.code)
    return need


def coverage(
    s: Session, j: Joiner, catalog: Catalog, settings: Settings, today: date
) -> list[dict[str, Any]]:
    """Who gets each needed role's messages for this joiner. `source` is None for a
    role nobody fills: the sweep lists it as unresolved. Missing roles come first."""
    out = []
    for role, codes in roles_needed(j, catalog).items():
        to = recipients(s, j, role, today, settings)
        if role in JOINER_PEOPLE:
            source = "joiner" if to else None
        elif to and list_people(s, role):
            source = "people"
        else:
            source = "env" if to else None
        out.append(
            {
                "role": role,
                "source": source,
                "recipients": [r.address for r in to],
                "tasks": codes,
            }
        )
    return sorted(out, key=lambda r: (r["source"] is not None, r["role"]))
