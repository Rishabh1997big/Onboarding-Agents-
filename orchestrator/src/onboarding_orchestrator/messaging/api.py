"""Job endpoints, called by Google Cloud with an OIDC token.

POST /tasks/dispatch/{outbox_id}  Cloud Tasks, one per outbox row.
    200 = done with this task (sent, shadowed, deferred, skipped, failed...).
    503 = try again later; Cloud Tasks retries with backoff.
POST /jobs/sweep                  Cloud Scheduler, every few minutes: queues the
    reminders and alerts that are due now (messaging/reminders.py) and books the
    fixed-time steps.
POST /tasks/run/{joiner_id}/{code}?at=<epoch>  Cloud Tasks, at a fixed-time step's
    time (10:00 welcome ...; messaging/actions.py). 503 only if called early.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..clients import Sender, TaskQueue, get_sender, get_task_queue
from ..db import get_db
from ..joiners.api import get_planner
from ..joiners.service import Planner
from ..security import require_oidc
from ..settings import Settings, get_settings
from .actions import run_step
from .dispatcher import dispatch, get_now
from .reminders import run_sweep, schedule_queued

router = APIRouter(tags=["tasks"], dependencies=[Depends(require_oidc)])


@router.post("/tasks/dispatch/{outbox_id}")
def dispatch_task(
    outbox_id: int,
    s: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    sender: Sender = Depends(get_sender),
    queue: TaskQueue = Depends(get_task_queue),
    now: datetime = Depends(get_now),
) -> JSONResponse:
    r = dispatch(s, outbox_id, settings=settings, sender=sender, queue=queue, now=now)
    return JSONResponse(
        {"outcome": r.outcome, "detail": r.detail}, status_code=503 if r.retry else 200
    )


@router.post("/jobs/sweep")
def sweep(
    s: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    planner: Planner = Depends(get_planner),
    queue: TaskQueue = Depends(get_task_queue),
    now: datetime = Depends(get_now),
) -> dict:
    r = run_sweep(s, planner, settings, queue, now)
    if r.disabled:
        return {"outcome": "disabled", "queued": 0, "rescheduled": 0, "unresolved": []}
    return {
        "outcome": "planned",
        "queued": len(r.queued),
        "rescheduled": len(r.rescheduled),
        "steps_scheduled": len(r.steps_scheduled),
        "actions_run": r.steps_run,
        "waiting": r.waiting,
        "unresolved": r.unresolved,
    }


@router.post("/tasks/run/{joiner_id}/{code}")
def run_fixed_step(
    joiner_id: int,
    code: str,
    at: int,
    s: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    planner: Planner = Depends(get_planner),
    queue: TaskQueue = Depends(get_task_queue),
    now: datetime = Depends(get_now),
) -> JSONResponse:
    r = run_step(s, planner, settings, now, joiner_id, code, at)
    schedule_queued(s, queue, r.outbox_ids)
    return JSONResponse(
        {"outcome": r.outcome, "detail": r.detail, "queued": len(r.outbox_ids)},
        status_code=503 if r.retry else 200,
    )
