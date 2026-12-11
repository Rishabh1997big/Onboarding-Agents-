"""Report routes.

POST /jobs/reports/{kind}   Cloud Scheduler (OIDC): send it if today is its day, once
GET  /api/reports/{kind}    the dashboard (signed-in staff): what it would say, sends nothing
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from ..clients import TaskQueue, get_task_queue
from ..db import get_db
from ..joiners.api import get_planner
from ..joiners.service import Planner
from ..messaging.dispatcher import get_now
from ..messaging.policy import IST
from ..messaging.reminders import schedule_queued
from ..security import get_viewer, require_oidc
from ..settings import Settings, get_settings
from .build import KINDS, RECIPIENTS, Report, build
from .send import run_report

router = APIRouter(tags=["reports"])


def _kind(kind: str) -> str:
    if kind not in KINDS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown report; known: {list(KINDS)}")
    return kind


def _view(r: Report) -> dict[str, Any]:
    return {
        "kind": r.kind,
        "period": r.period,
        "due": r.due,
        "why_not": r.why_not or None,
        "to": list(RECIPIENTS[r.kind]),
        "subject": r.subject,
        "body": r.body,
    }


@router.post("/jobs/reports/{kind}", dependencies=[Depends(require_oidc)])
def send(
    kind: str,
    s: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    planner: Planner = Depends(get_planner),
    queue: TaskQueue = Depends(get_task_queue),
    now: datetime = Depends(get_now),
) -> dict[str, Any]:
    r = run_report(s, planner, settings, _kind(kind), now)
    schedule_queued(s, queue, r.outbox_ids)
    return {
        "outcome": r.outcome,
        "queued": len(r.outbox_ids),
        "unresolved": r.unresolved,
        "why_not": r.report.why_not if r.report and r.outcome == "not_due" else None,
    }


@router.get("/api/reports/{kind}", dependencies=[Depends(get_viewer)])
def preview(
    kind: str,
    on: date | None = None,
    s: Session = Depends(get_db),
    planner: Planner = Depends(get_planner),
    now: datetime = Depends(get_now),
) -> dict[str, Any]:
    """The report as it would be on `on` (default today); `due` says if it would go."""
    return _view(build(s, planner, _kind(kind), on or now.astimezone(IST).date()))
