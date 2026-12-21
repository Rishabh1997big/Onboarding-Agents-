"""/api/joiners: create joiners, change their details, mark tasks done.

Signed-in staff only (security/dashboard.py): everyone reads; changes are HR's,
and the audit log names the person (dash:<email>).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from ..catalog import catalog_version, get_catalog
from ..db import Joiner, JoinerStatus, get_session
from ..engine import Assessment, Summary, load_calendar
from ..messaging.actions import status_of
from ..messaging.dispatcher import get_now
from ..security.dashboard import Viewer, get_viewer, require_hr
from ..settings import Settings, get_settings
from . import service
from .schemas import (
    BackgroundCheckResult,
    JoinerCreate,
    JoinerUpdate,
    TaskOutcomeUpdate,
    TaskSessionUpdate,
    TaskStatusUpdate,
)
from .service import Conflict, Invalid, NotFound, Planner

router = APIRouter(prefix="/api/joiners", tags=["joiners"], dependencies=[Depends(get_viewer)])


def get_planner() -> Planner:
    return Planner(get_catalog(), catalog_version(), load_calendar())


def _errors(e: Exception) -> HTTPException:
    if isinstance(e, NotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, str(e))
    if isinstance(e, Conflict):
        return HTTPException(status.HTTP_409_CONFLICT, str(e))
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e))


def _joiner(j: Joiner) -> dict[str, Any]:
    cols = Joiner.__table__.columns.keys()
    out = {k: getattr(j, k) for k in cols}
    for k in ("work_mode", "status"):
        out[k] = out[k].value
    return out


def _summary(s: Summary) -> dict[str, Any]:
    return s.__dict__ | {"overdue_by_owner": dict(s.overdue_by_owner)}


def _view(j: Joiner, planner: Planner, today: date, with_tasks: bool) -> dict[str, Any]:
    rows, summ = service.assess(j, planner, today)
    out: dict[str, Any] = {"joiner": _joiner(j), "today": today, "summary": _summary(summ)}
    if with_tasks:
        out["tasks"] = [_task(r, j) for r in rows]
    return out


def _task(r: Assessment, j: Joiner) -> dict[str, Any]:
    inst = next((t for t in j.tasks if t.task_code == r.code), None)
    return r.__dict__ | {
        "completed_on": inst.completed_on if inst else None,
        "completed_by": inst.completed_by if inst else None,
    }


@router.post("", status_code=status.HTTP_201_CREATED)
def create(
    body: JoinerCreate,
    today: date | None = None,
    s: Session = Depends(get_session),
    planner: Planner = Depends(get_planner),
    viewer: Viewer = Depends(require_hr),
) -> dict[str, Any]:
    day = today or service.today_ist()
    if body.tracked_from is None:  # the agent starts the day the joiner is added
        body = body.model_copy(update={"tracked_from": day})
    try:
        j = service.create_joiner(s, body, planner, viewer.actor)
    except (Conflict, Invalid) as e:
        raise _errors(e) from e
    return _view(j, planner, day, with_tasks=False)


@router.get("")
def list_(
    status_: JoinerStatus | None = Query(default=None, alias="status"),
    today: date | None = None,
    s: Session = Depends(get_session),
    planner: Planner = Depends(get_planner),
) -> list[dict[str, Any]]:
    day = today or service.today_ist()
    return [_view(j, planner, day, with_tasks=False) for j in service.list_joiners(s, status_)]


@router.get("/{joiner_id}")
def detail(
    joiner_id: int,
    today: date | None = None,
    s: Session = Depends(get_session),
    planner: Planner = Depends(get_planner),
) -> dict[str, Any]:
    try:
        j = service.get_joiner(s, joiner_id)
    except NotFound as e:
        raise _errors(e) from e
    return _view(j, planner, today or service.today_ist(), with_tasks=True)


@router.patch("/{joiner_id}")
def update(
    joiner_id: int,
    body: JoinerUpdate,
    today: date | None = None,
    s: Session = Depends(get_session),
    planner: Planner = Depends(get_planner),
    viewer: Viewer = Depends(require_hr),
) -> dict[str, Any]:
    try:
        j = service.update_joiner(s, joiner_id, body, planner, viewer.actor)
    except (NotFound, Conflict, Invalid) as e:
        raise _errors(e) from e
    return _view(j, planner, today or service.today_ist(), with_tasks=True)


@router.put("/{joiner_id}/tasks/{code}")
def set_task(
    joiner_id: int,
    code: str,
    body: TaskStatusUpdate,
    s: Session = Depends(get_session),
    viewer: Viewer = Depends(require_hr),
) -> dict[str, Any]:
    try:
        inst = service.set_task_status(
            s, joiner_id, code, body.status, body.completed_on, viewer.actor
        )
    except (NotFound, Invalid) as e:
        raise _errors(e) from e
    return {
        "joiner_id": joiner_id,
        "code": inst.task_code,
        "status": inst.status.value,
        "completed_on": inst.completed_on,
        "completed_by": inst.completed_by,
    }


@router.put("/{joiner_id}/tasks/{code}/outcome")
def set_outcome(
    joiner_id: int,
    code: str,
    body: TaskOutcomeUpdate,
    s: Session = Depends(get_session),
    planner: Planner = Depends(get_planner),
    viewer: Viewer = Depends(require_hr),
) -> dict[str, Any]:
    """Record a task's answer. Its alerts are queued by the next reminder sweep
    (POST /jobs/sweep, every few minutes)."""
    try:
        inst = service.set_task_outcome(s, joiner_id, code, body.outcome, planner, viewer.actor)
    except (NotFound, Invalid) as e:
        raise _errors(e) from e
    return {
        "joiner_id": joiner_id,
        "code": inst.task_code,
        "outcome": inst.outcome,
        "outcome_at": inst.outcome_at,
    }


@router.put("/{joiner_id}/tasks/{code}/session")
def set_session(
    joiner_id: int,
    code: str,
    body: TaskSessionUpdate,
    s: Session = Depends(get_session),
    viewer: Viewer = Depends(require_hr),
    planner: Planner = Depends(get_planner),
) -> dict[str, Any]:
    """Set when the session starts. A group session (Vidit's vision session ...) gets
    the same time for everyone in its group: `shared_with` lists them."""
    try:
        r = service.set_task_session(
            s, joiner_id, code, body.starts_at, viewer.actor, planner.catalog
        )
    except (NotFound, Invalid) as e:
        raise _errors(e) from e
    return {
        "joiner_id": joiner_id,
        "code": r.inst.task_code,
        "session_at": r.inst.session_at,
        "shared_with": r.shared_with,
    }


@router.post("/{joiner_id}/background-check")
def background_check(
    joiner_id: int,
    body: BackgroundCheckResult,
    s: Session = Depends(get_session),
    planner: Planner = Depends(get_planner),
    viewer: Viewer = Depends(require_hr),
) -> dict[str, Any]:
    """Record the background-check result (ONB-003). The next sweep sends the
    Approve / Hold / Reject question; a concern alerts Shweta and Niranjan."""
    try:
        inst = service.record_background_check(
            s, joiner_id, body.report_file_id, body.summary, body.concerns, planner, viewer.actor
        )
    except (NotFound, Invalid) as e:
        raise _errors(e) from e
    return {"joiner_id": joiner_id, "code": inst.task_code, "outcome": inst.outcome}


@router.get("/{joiner_id}/actions")
def actions(
    joiner_id: int,
    s: Session = Depends(get_session),
    planner: Planner = Depends(get_planner),
    settings: Settings = Depends(get_settings),
    now: datetime = Depends(get_now),
) -> list[dict[str, Any]]:
    """What the agent will do, has done or is waiting for, task by task."""
    try:
        j = service.get_joiner(s, joiner_id)
    except NotFound as e:
        raise _errors(e) from e
    return status_of(s, planner, settings, j, now)


@router.get("/{joiner_id}/audit")
def audit(joiner_id: int, s: Session = Depends(get_session)) -> list[dict[str, Any]]:
    try:
        rows = service.audit_trail(s, joiner_id)
    except NotFound as e:
        raise _errors(e) from e
    return [
        {"at": r.at, "actor": r.actor, "entity": r.entity, "event": r.event, "data": r.data}
        for r in rows
    ]
