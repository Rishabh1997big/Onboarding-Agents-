"""Texts for the agent's actions: config/messages.yaml, filled in for one joiner.

A {placeholder} whose value is unknown (no manager yet, a link HR has not given)
is reported as missing, and the action waits; nothing goes out with a hole in it.
"""

from __future__ import annotations

import os
import string
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..catalog.schema import PERSON_ROLES, Task
from ..db import Joiner, Person, TaskInstance
from ..engine import WorkMode
from ..people.roles import JOINER_PEOPLE, NOT_A_STAFF_ROLE
from ..settings import Settings
from .policy import IST

_DEFAULT_PATH = Path(__file__).resolve().parents[4] / "config" / "messages.yaml"


@dataclass(frozen=True)
class Messages:
    links: dict[str, str]
    documents: tuple[str, ...]
    templates: dict[str, dict[str, str]]

    def template(self, key: str) -> dict[str, str]:
        if key not in self.templates:
            raise KeyError(f"no template {key!r} in messages.yaml")
        return self.templates[key] or {}


def load_messages(path: Path | str | None = None) -> Messages:
    p = Path(path or os.environ.get("MESSAGES_PATH") or _DEFAULT_PATH)
    with p.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    links = {k: (v or "").strip() for k, v in (data.get("links") or {}).items()}
    return Messages(links, tuple(data.get("documents") or ()), dict(data.get("templates") or {}))


@lru_cache(maxsize=1)
def get_messages() -> Messages:
    return load_messages()


def placeholders(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


@dataclass(frozen=True)
class Rendered:
    subject: str
    body: str
    missing: tuple[str, ...]  # placeholders with no value: do not send


def render(template: dict[str, str], ctx: dict[str, Any]) -> Rendered:
    parts = {k: template.get(k, "") for k in ("subject", "body")}
    names = set().union(*(placeholders(v) for v in parts.values()))
    missing = sorted(n for n in names if ctx.get(n) in (None, ""))
    if missing:
        return Rendered("", "", tuple(missing))
    values = {n: ctx[n] for n in names}
    return Rendered(parts["subject"].format(**values), parts["body"].strip().format(**values), ())


def names(people: list[str]) -> str:
    """'Asha', 'Asha and Ravi', 'Asha, Ravi and Meena'."""
    if len(people) < 2:
        return "".join(people)
    return f"{', '.join(people[:-1])} and {people[-1]}"


def joiner_line(j: Joiner) -> str:
    """One line of a group request: the joiner and their joining date."""
    return f"   - {j.name} (joins {_day(j.doj)})"


def _day(d: date | None) -> str | None:
    return f"{d:%d %b %Y}" if d else None


def _person(p: Person | None) -> dict[str, str | None]:
    if p is None:
        return {"": None, "_email": None, "_phone": None}
    return {"": p.name, "_email": p.email, "_phone": p.phone}


def context(
    s: Session,
    j: Joiner,
    task: Task,
    inst: TaskInstance,
    settings: Settings,
    messages: Messages,
) -> dict[str, Any]:
    """Everything a template may use, for this joiner and task. Unknown = None."""
    work_mode = "in the office" if j.work_mode == WorkMode.WFO else "from home"
    ctx: dict[str, Any] = {
        "joiner": j.name,
        "first": j.name.split()[0],
        "doj": _day(j.doj),
        "doj_weekday": f"{j.doj:%A}",
        "offer_date": _day(j.offer_accepted_on),
        "work_mode": work_mode,
        "designation": j.designation,
        "department": j.department,
        "emp_code": j.emp_code,
        "work_email": j.work_email,
        "personal_email": j.personal_email,
        "laptop": j.laptop_type,
        "seat": j.seat,
        "delivery_address": j.delivery_address,
        "birth_date": _day(j.birth_date),
        "task": task.name,
        # a group session lists everyone in it (actions.py); for one joiner, just them
        "joiners": j.name,
        "joiner_list": joiner_line(j),
        "documents": "\n".join(f"   - {d}" for d in messages.documents) or None,
        "dashboard_url": settings.dashboard_url or None,
    }
    for role, col in JOINER_PEOPLE.items():
        pid = getattr(j, col)
        for suffix, v in _person(s.get(Person, pid) if pid else None).items():
            ctx[role + suffix] = v
    for role in sorted(PERSON_ROLES - set(JOINER_PEOPLE) - NOT_A_STAFF_ROLE):
        p = s.scalar(select(Person).where(Person.roles.contains([role])).order_by(Person.id))
        ctx[role] = p.name if p else role.replace("_", " ").title()
    for k, v in messages.links.items():
        ctx[f"link_{k}"] = v or None
    if inst.session_at is not None:
        local = inst.session_at.astimezone(IST)
        ctx["session_date"] = _day(local.date())
        ctx["session_time"] = f"{local:%H:%M}"
    for k, v in (inst.data or {}).items():
        ctx.setdefault(k, v if not isinstance(v, datetime) else v.isoformat())
    ctx["welcome_list"] = welcome_line(ctx)
    return ctx


def welcome_line(ctx: dict[str, Any]) -> str | None:
    """One joiner's line in a group welcome post; None while a detail is unknown."""
    need = ("joiner", "designation", "department", "manager")
    if any(ctx.get(k) in (None, "") for k in need):
        return None
    name, role, team, manager = (ctx[k] for k in need)
    return f"   - {name}, {role} in {team}, with {manager}"
