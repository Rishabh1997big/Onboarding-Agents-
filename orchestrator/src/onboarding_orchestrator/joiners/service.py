"""Joiners and their task instances in PostgreSQL.

Every write goes through this module and adds an audit_log row in the same
transaction. Planning is idempotent: `sync_tasks` can run any number of times
and only changes what the engine now says is different.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from ..catalog import Catalog
from ..db import AuditLog, Joiner, JoinerStatus, TaskInstance
from ..engine import (
    Assessment,
    JoinerProfile,
    Summary,
    TaskState,
    TaskStatus,
    WorkCalendar,
    applies,
    assess_joiner,
    due_date,
    summarize,
)
from .schemas import JoinerCreate, JoinerUpdate

IST = ZoneInfo("Asia/Kolkata")


def today_ist() -> date:
    return datetime.now(IST).date()


class NotFound(LookupError):
    pass


class Conflict(ValueError):
    pass


class Invalid(ValueError):
    pass


@dataclass(frozen=True)
class Planner:
    """What planning needs besides the database: catalog, its version, holidays."""

    catalog: Catalog
    version: str
    calendar: WorkCalendar


def audit(
    s: Session, actor: str, entity: str, entity_id: Any, event: str, data: dict | None = None
) -> None:
    s.add(
        AuditLog(actor=actor, entity=entity, entity_id=str(entity_id), event=event, data=data or {})
    )


def profile_of(j: Joiner) -> JoinerProfile:
    return JoinerProfile(
        offer_accepted_on=j.offer_accepted_on,
        doj=j.doj,
        work_mode=j.work_mode,
        is_vts=j.is_vts,
        is_fresher=j.is_fresher,
        is_senior=j.is_senior,
        is_finance_hr=j.is_finance_hr,
    )


def get_joiner(s: Session, joiner_id: int) -> Joiner:
    j = s.get(Joiner, joiner_id, options=[selectinload(Joiner.tasks)])
    if j is None:
        raise NotFound(f"joiner {joiner_id} not found")
    return j


def list_joiners(s: Session, status: JoinerStatus | None = None) -> list[Joiner]:
    q = select(Joiner).options(selectinload(Joiner.tasks)).order_by(Joiner.doj, Joiner.id)
    if status is not None:
        q = q.where(Joiner.status == status)
    return list(s.scalars(q))


def create_joiner(s: Session, data: JoinerCreate, planner: Planner, actor: str) -> Joiner:
    _check_dates(data.offer_accepted_on, data.doj)
    taken = s.scalar(
        select(Joiner.id).where(
            func.lower(Joiner.personal_email) == data.personal_email.lower(),
            Joiner.status == JoinerStatus.ACTIVE,
        )
    )
    if taken is not None:
        raise Conflict(f"an active joiner with this personal email already exists (id {taken})")

    j = Joiner(**data.model_dump())
    s.add(j)
    _flush(s)
    changes = sync_tasks(s, j, planner)
    audit(s, actor, "joiner", j.id, "created", {"fields": data.model_dump(mode="json")})
    audit(s, actor, "joiner", j.id, "tasks_planned", {"count": len(changes)})
    return j


def update_joiner(
    s: Session, joiner_id: int, patch: JoinerUpdate, planner: Planner, actor: str
) -> Joiner:
    j = get_joiner(s, joiner_id)
    changes = patch.model_dump(exclude_unset=True)
    before = {k: getattr(j, k) for k in changes}
    _check_dates(changes.get("offer_accepted_on", j.offer_accepted_on), changes.get("doj", j.doj))
    for k, v in changes.items():
        setattr(j, k, v)
    _flush(s)
    diff = {k: [_jsonable(before[k]), _jsonable(v)] for k, v in changes.items() if before[k] != v}
    if not diff:
        return j
    audit(s, actor, "joiner", j.id, "updated", {"changed": diff})
    replanned = sync_tasks(s, j, planner)
    if replanned:
        audit(s, actor, "joiner", j.id, "tasks_replanned", {"changes": replanned})
    return j


def sync_tasks(s: Session, j: Joiner, planner: Planner) -> list[dict]:
    """Create missing task instances and refresh applicability and due dates of
    open ones. Completed tasks keep their history. Placeholders are not planned."""
    p = profile_of(j)
    existing = {t.task_code: t for t in j.tasks}
    changes: list[dict] = []
    for task in planner.catalog.active:
        ok = applies(task, p)
        due = due_date(task, p, planner.calendar) if ok else None
        inst = existing.get(task.code)
        if inst is None:
            j.tasks.append(
                TaskInstance(
                    task_code=task.code,
                    catalog_version=planner.version,
                    applicable=ok,
                    due_on=due,
                )
            )
            changes.append({"code": task.code, "applicable": ok, "due_on": _jsonable(due)})
        elif inst.status != TaskStatus.COMPLETED and (inst.applicable, inst.due_on) != (ok, due):
            changes.append(
                {
                    "code": task.code,
                    "applicable": [inst.applicable, ok],
                    "due_on": [_jsonable(inst.due_on), _jsonable(due)],
                }
            )
            inst.applicable, inst.due_on, inst.catalog_version = ok, due, planner.version
    _flush(s)
    return changes


def set_task_status(
    s: Session,
    joiner_id: int,
    code: str,
    status: TaskStatus,
    completed_on: date | None,
    actor: str,
) -> TaskInstance:
    j = get_joiner(s, joiner_id)
    inst = next((t for t in j.tasks if t.task_code == code.upper()), None)
    if inst is None:
        raise NotFound(f"{code} is not planned for joiner {joiner_id}")
    if not inst.applicable:
        raise Invalid(f"{inst.task_code} does not apply to this joiner")
    if status == TaskStatus.COMPLETED:
        completed_on = completed_on or today_ist()
        if completed_on < j.offer_accepted_on:
            raise Invalid("completed_on is before the offer was accepted")
        if completed_on > today_ist():
            raise Invalid("completed_on is in the future")
    elif completed_on is not None:
        raise Invalid("completed_on is only for status 'completed'")

    before = (inst.status, inst.completed_on)
    if before == (status, completed_on):
        return inst  # same request twice: nothing to do
    inst.status = status
    inst.completed_on = completed_on
    inst.completed_at = datetime.now(IST) if status == TaskStatus.COMPLETED else None
    inst.completed_by = actor if status == TaskStatus.COMPLETED else None
    _flush(s)
    audit(
        s,
        actor,
        "task_instance",
        inst.id,
        "status_changed",
        {
            "joiner_id": j.id,
            "code": inst.task_code,
            "from": [before[0].value, _jsonable(before[1])],
            "to": [status.value, _jsonable(completed_on)],
        },
    )
    return inst


def assess(j: Joiner, planner: Planner, today: date) -> tuple[list[Assessment], Summary]:
    states = {
        t.task_code: TaskState(t.status, t.completed_on)
        for t in j.tasks
        if t.status != TaskStatus.NOT_STARTED
    }
    rows = assess_joiner(planner.catalog, profile_of(j), today, planner.calendar, states)
    return rows, summarize(rows)


def audit_trail(s: Session, joiner_id: int) -> list[AuditLog]:
    get_joiner(s, joiner_id)
    task_ids = select(TaskInstance.id.cast(AuditLog.entity_id.type)).where(
        TaskInstance.joiner_id == joiner_id
    )
    q = (
        select(AuditLog)
        .where(
            ((AuditLog.entity == "joiner") & (AuditLog.entity_id == str(joiner_id)))
            | ((AuditLog.entity == "task_instance") & AuditLog.entity_id.in_(task_ids))
        )
        .order_by(AuditLog.at, AuditLog.id)
    )
    return list(s.scalars(q))


def _check_dates(offer: date, doj: date) -> None:
    if offer > doj:
        raise Invalid("offer_accepted_on is after the date of joining")


def _flush(s: Session) -> None:
    try:
        s.flush()
    except IntegrityError as e:
        raise Conflict(str(e.orig).splitlines()[0]) from e


def _jsonable(v: Any) -> Any:
    return v.isoformat() if isinstance(v, date) else getattr(v, "value", v)
