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

from ..catalog import Catalog, get_catalog
from ..catalog.schema import DoneWhen
from ..db import AuditLog, JobRun, Joiner, JoinerStatus, Person, TaskInstance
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
from ..people.roles import JOINER_PEOPLE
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


def before_agent(j: Joiner, inst: TaskInstance) -> bool:
    """The step was due before the agent took the joiner on (a joiner added late):
    HR's to settle, so the agent neither runs it, chases it nor waits for it."""
    return j.tracked_from is not None and inst.due_on is not None and inst.due_on < j.tracked_from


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
    check_assignments(s, data.model_dump())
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
    check_assignments(s, changes)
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
    inst = _instance(j, code)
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


def _instance(j: Joiner, code: str) -> TaskInstance:
    inst = next((t for t in j.tasks if t.task_code == code.upper()), None)
    if inst is None:
        raise NotFound(f"{code} is not planned for joiner {j.id}")
    if not inst.applicable:
        raise Invalid(f"{inst.task_code} does not apply to this joiner")
    return inst


def set_task_outcome(
    s: Session, joiner_id: int, code: str, outcome: str, planner: Planner, actor: str
) -> TaskInstance:
    """Record the answer a task got (e.g. the laptop arrived: yes / no). The reminder
    planner sends the task's on_outcome follow-ups from it."""
    j = get_joiner(s, joiner_id)
    inst = _instance(j, code)
    allowed = planner.catalog.get(inst.task_code).outcomes
    if outcome not in allowed:
        raise Invalid(f"{inst.task_code} answers are {list(allowed) or 'none'}, not {outcome!r}")
    if inst.outcome == outcome:
        return inst  # same answer again: keep its time, so alerts are not repeated
    before = inst.outcome
    task = planner.catalog.get(inst.task_code)
    now = datetime.now(IST)
    inst.outcome, inst.outcome_at = outcome, now
    if (
        task.finish == DoneWhen.ANSWER
        and outcome in task.finishing_outcomes
        and inst.status != TaskStatus.COMPLETED
    ):
        inst.status, inst.completed_on, inst.completed_at = TaskStatus.COMPLETED, now.date(), now
        inst.completed_by = actor
    _flush(s)
    audit(
        s,
        actor,
        "task_instance",
        inst.id,
        "outcome_recorded",
        {"joiner_id": j.id, "code": inst.task_code, "from": before, "to": outcome},
    )
    return inst


BACKGROUND_CHECK = "ONB-003"
STARTED_BY_JOINER = "ONB-002"  # a result means the joiner did their part


def record_background_check(
    s: Session,
    joiner_id: int,
    report_file_id: str,
    summary: str,
    concerns: bool,
    planner: Planner,
    actor: str,
) -> TaskInstance:
    """The background-check result arrived: keep the report and summary on ONB-003
    (its question to Shweta and Niranjan waits for them; ONB-058 saves the report).
    A concern is recorded as the concern_found answer, which alerts them at once.
    ONB-002 (the joiner starts the check) is marked done if it is still open."""
    j = get_joiner(s, joiner_id)
    inst = _instance(j, BACKGROUND_CHECK)
    started = next((t for t in j.tasks if t.task_code == STARTED_BY_JOINER), None)
    if started is not None and started.applicable and started.status != TaskStatus.COMPLETED:
        now = datetime.now(IST)
        started.status, started.completed_at, started.completed_by = (
            TaskStatus.COMPLETED,
            now,
            actor,
        )
        started.completed_on = max(now.date(), j.offer_accepted_on)
        audit(
            s,
            actor,
            "task_instance",
            started.id,
            "status_changed",
            {"joiner_id": j.id, "code": STARTED_BY_JOINER, "to": ["completed", "result in"]},
        )
    inst.data = {
        **(inst.data or {}),
        "report_file_id": report_file_id,
        "report_summary": summary,
        "concerns": concerns,
    }
    _flush(s)
    audit(
        s,
        actor,
        "task_instance",
        inst.id,
        "background_check_result",
        {"joiner_id": j.id, "report_file_id": report_file_id, "concerns": concerns},
    )
    if concerns:
        set_task_outcome(s, joiner_id, BACKGROUND_CHECK, "concern_found", planner, actor)
    return inst


@dataclass(frozen=True)
class SessionSet:
    inst: TaskInstance
    shared_with: list[int]  # the other joiners the same time was set for (group session)


def set_task_session(
    s: Session,
    joiner_id: int,
    code: str,
    starts_at: datetime | None,
    actor: str,
    catalog: Catalog | None = None,
) -> SessionSet:
    """Record (or clear, with None) when the task's calendar session starts.

    For a group session (a calendar action with ``shared: true``) the time is one
    session for the whole group, so it is also set for the other joiners in it:
    those the host was asked about and who have no time yet, or, when the time is
    changed, those booked at the old time and not yet invited. Clearing stays with
    this joiner."""
    if starts_at is not None and starts_at.tzinfo is None:
        raise Invalid("starts_at needs a time zone, e.g. 2027-01-04T11:00:00+05:30")
    j = get_joiner(s, joiner_id)
    inst = _instance(j, code)
    if inst.session_at == starts_at:
        return SessionSet(inst, [])
    before = inst.session_at
    inst.session_at = starts_at
    others = []
    if starts_at is not None:
        others = _same_group(s, inst, before, catalog or get_catalog())
        for o in others:
            o.session_at = starts_at
    _flush(s)
    audit(
        s,
        actor,
        "task_instance",
        inst.id,
        "session_set",
        {
            "joiner_id": j.id,
            "code": inst.task_code,
            "from": before and before.isoformat(),
            "to": starts_at and starts_at.isoformat(),
            "shared_with": [o.joiner_id for o in others],
        },
    )
    return SessionSet(inst, [o.joiner_id for o in others])


def _same_group(
    s: Session, inst: TaskInstance, before: datetime | None, catalog: Catalog
) -> list[TaskInstance]:
    """The other open instances in the same group session as `inst` (see above)."""
    task = catalog.get(inst.task_code)
    a = task.shared_session
    if a is None:
        return []
    q = (
        select(TaskInstance)
        .join(Joiner, TaskInstance.joiner_id == Joiner.id)
        .where(
            TaskInstance.task_code == inst.task_code,
            TaskInstance.id != inst.id,
            TaskInstance.applicable.is_(True),
            TaskInstance.status != TaskStatus.COMPLETED,
            Joiner.status == JoinerStatus.ACTIVE,
        )
    )
    if before is not None:
        return list(s.scalars(q.where(TaskInstance.session_at == before)))
    waiting = list(s.scalars(q.where(TaskInstance.session_at.is_(None))))
    index = task.actions.index(a)
    asked = set(
        s.scalars(
            select(JobRun.period_key).where(
                JobRun.period_key.in_(
                    [f"act|j{o.joiner_id}|{task.code}|{index}|ask" for o in waiting]
                )
            )
        )
    )
    return [o for o in waiting if f"act|j{o.joiner_id}|{task.code}|{index}|ask" in asked]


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


def check_assignments(s: Session, values: dict[str, Any]) -> None:
    """The joiner's manager_id, mentor_id ... must name existing people."""
    for col in JOINER_PEOPLE.values():
        pid = values.get(col)
        if pid is not None and s.get(Person, pid) is None:
            raise Invalid(f"{col} {pid}: no such person; add them with POST /api/people")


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
