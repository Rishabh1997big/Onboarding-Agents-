"""Approval routes.

/api/approvals                 the dashboard: list pending, decide (signed-in approver only).
POST /chat/actions             the 1:1 router forwards card clicks with app=onboarding.
    Body: the raw Chat add-on event (chat.buttonClickedPayload, chat.user,
    commonEventObject.parameters), as the HR agent receives it. The answer replaces
    the clicked card. Never answers 500: the router shares one budget for all apps.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from ..clients import TaskQueue, get_task_queue
from ..db import Approval, Joiner, TaskInstance, get_db
from ..engine import TaskStatus
from ..joiners import service as joiners
from ..joiners.api import get_planner
from ..joiners.service import Invalid, NotFound, Planner
from ..messaging.dispatcher import get_now
from ..messaging.reminders import schedule_queued
from ..people.roles import HR_ROLES
from ..security import require_router_oidc
from ..security.dashboard import Viewer, get_viewer
from ..settings import Settings, get_settings
from . import cards
from .service import Actor, decide, find_person, may_act, pending

log = logging.getLogger(__name__)
router = APIRouter(tags=["approvals"])


def _approval(a: Approval) -> dict[str, Any]:
    return {
        "id": a.id,
        "task_instance_id": a.task_instance_id,
        "kind": a.kind,
        "draft": a.draft,
        "decision": a.decision,
        "decided_by": a.decided_by,
        "decided_at": a.decided_at,
        "card_message_id": a.card_message_id,
        "created_at": a.created_at,
    }


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "hold", "reject"]


@router.get("/api/approvals")
def list_pending(
    s: Session = Depends(get_db), viewer: Viewer = Depends(get_viewer)
) -> list[dict[str, Any]]:
    """Approvals not yet approved or rejected (including those on hold)."""
    return [_approval(a) for a in pending(s)]


@router.post("/api/approvals/{approval_id}/decision")
def decide_api(
    approval_id: int,
    body: DecisionIn,
    s: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    planner: Planner = Depends(get_planner),
    queue: TaskQueue = Depends(get_task_queue),
    now: datetime = Depends(get_now),
    viewer: Viewer = Depends(get_viewer),
) -> dict[str, Any]:
    """Only a person holding the approver role may decide (as from the Chat card)."""
    actor = Actor(viewer.actor, email=viewer.email, check_role=viewer.verified)
    d = decide(s, approval_id, body.decision, actor, planner, now, settings)
    if d.outcome == "not_allowed":
        raise HTTPException(status.HTTP_403_FORBIDDEN, d.message)
    if d.outcome == "not_found":
        raise HTTPException(status.HTTP_404_NOT_FOUND, d.message)
    if d.outcome == "inactive":
        raise HTTPException(status.HTTP_409_CONFLICT, d.message)
    s.commit()
    schedule_queued(s, queue, d.outbox_ids)
    return {"outcome": d.outcome, "message": d.message, "approval": _approval(d.approval)}


# ---- Chat card clicks ------------------------------------------------------------


@router.post("/chat/actions", dependencies=[Depends(require_router_oidc)])
def chat_action(
    event: Annotated[dict[str, Any], Body()],
    s: Session = Depends(get_db),
    planner: Planner = Depends(get_planner),
    settings: Settings = Depends(get_settings),
    queue: TaskQueue = Depends(get_task_queue),
    now: datetime = Depends(get_now),
) -> dict[str, Any]:
    try:
        title, rows, ids = handle_click(s, event, planner, settings, now)
    except Exception:  # noqa: BLE001 - never 500 back into the shared router
        log.exception("chat action failed")
        s.rollback()
        return cards.update_response(cards.done_card("Something went wrong; please try again"))
    if title is None:
        return {}
    s.commit()
    schedule_queued(s, queue, ids)
    return cards.update_response(cards.done_card(title, rows))


def handle_click(
    s: Session, event: dict[str, Any], planner: Planner, settings: Settings, now: datetime
) -> tuple[str | None, list[tuple[str, str]], list[int]]:
    """(card title, rows, outbox ids). Title None: not ours, answer {}."""
    params = dict((event.get("commonEventObject") or {}).get("parameters") or {})
    fn = params.get("fn", "")
    if params.get("app") != settings.chat_app_id or fn not in cards.ACTIONS:
        log.warning("ignored click app=%r fn=%r", params.get("app"), fn)
        return None, [], []
    user = (event.get("chat") or {}).get("user") or {}
    actor = Actor(
        label=user.get("displayName") or user.get("email") or "chat",
        email=(user.get("email") or "").strip().lower(),
        chat_user=user.get("name") or "",
    )
    if not actor.email and not actor.chat_user:
        return "Couldn't verify who clicked", [], []

    if fn in cards.DECISIONS and params.get("approval"):
        d = decide(
            s, _int(params.get("approval")), cards.DECISIONS[fn], actor, planner, now, settings
        )
        if d.outcome == "not_allowed":
            s.rollback()
        return d.message, [], d.outbox_ids
    if fn == cards.EDIT:
        return (
            "Editing comes with the AI agent",
            [("For now", "Reject, then send your own version by hand.")],
            [],
        )
    return _task_click(s, fn, params, actor, planner)


def _task_click(s, fn, params, actor: Actor, planner: Planner):
    """An answer button (ob_yes ... with the answer in `answer`) records the task's
    answer; ob_done completes it (Done, or Signed for a document). Allowed: staff
    holding one of the task's roles, HR (HR_ROLES), and the joiner for their own task."""
    inst = s.get(TaskInstance, _int(params.get("task")))
    if inst is None:
        return "This task no longer exists", [], []
    j = s.get(Joiner, inst.joiner_id)
    task = planner.catalog.get(inst.task_code)
    roles = _task_roles(task)
    person = find_person(s, actor)
    is_joiner = "new_joiner" in roles and (
        (actor.chat_user and actor.chat_user == j.chat_user_id)
        or (actor.email and actor.email == (j.work_email or "").lower())
    )
    if not is_joiner and not may_act(s, person, j, roles | HR_ROLES):
        return "Only BigStep staff on this task, HR or the joiner can answer it", [], []
    name = j.name if is_joiner else person.name
    who = f"chat:{actor.email or actor.chat_user}"
    try:
        if fn == cards.DONE:
            joiners.set_task_status(
                s, inst.joiner_id, inst.task_code, TaskStatus.COMPLETED, None, who
            )
            return f"{inst.task_code} marked done by {name}", [], []
        answer = params.get("answer") or cards.ANSWERS.get(fn) or cards.DECISIONS.get(fn)
        joiners.set_task_outcome(s, inst.joiner_id, inst.task_code, answer, planner, who)
    except (NotFound, Invalid) as e:
        s.rollback()
        return str(e), [], []
    return f"Answer recorded: {answer}", [("By", name), ("Task", inst.task_code)], []


def _task_roles(task) -> set[str]:
    roles = {task.owner, *task.to, *task.approver}
    for a in task.actions:
        roles |= set(a.to)
    return roles


def _int(v: Any) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0
