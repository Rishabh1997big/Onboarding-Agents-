"""POST /tasks/dispatch/{outbox_id}: called by Cloud Tasks with an OIDC token.

200 = done with this task (sent, shadowed, deferred, skipped, failed...).
503 = try again later; Cloud Tasks retries with backoff.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..clients import Sender, TaskQueue, get_sender, get_task_queue
from ..db import get_db
from ..security import require_oidc
from ..settings import Settings, get_settings
from .dispatcher import dispatch, get_now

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
