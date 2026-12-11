"""Fixed-time steps (docs/ARCHITECTURE.md, flow C): catalog tasks with a `time`,
e.g. ONB-016 welcome 08:00, ONB-017 laptop check 09:30, ONB-038 checklist 16:00.

The sweep books a Cloud Task for each step up to LOOKAHEAD ahead; Cloud Tasks
calls ``POST /tasks/run/{joiner_id}/{code}?at=<epoch>`` at that time. The sweep
also runs a step itself if its time has passed (a lost Cloud Task).

A run:
1. Does nothing if the step no longer matches: joiner not active, task done or not
   applicable, or `at` is no longer the planned time (the joining date moved).
2. Runs once: a ``job_runs`` row per joiner, step and time.
3. Is skipped as ``missed`` more than LATE_LIMIT after its time (no 8:00 welcome at 3 PM).
4. Then, by the task's execution:
   - agent_does_it: queue the message to the joiner. A task that waits for an answer
     (`outcomes`, e.g. the laptop yes/no) becomes in_progress, any other is completed.
   - agent_prepares_person_approves: store the joiner's message as a draft in
     ``approvals``, ask the approver to review it, mark the task waiting_for_approval.
     Staff on Chat get a card with Approve / Hold / Reject (approvals/); approving
     sends the draft to the joiner.

Messages to the joiner are marked ``exempt``; see FIXED_TIME_EXEMPT in settings.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, selectinload

from ..approvals.cards import review_card
from ..catalog.schema import Execution, Task
from ..clients import TaskQueue
from ..db import (
    Approval,
    Audience,
    Channel,
    JobRun,
    Joiner,
    JoinerStatus,
    Person,
    TaskInstance,
)
from ..engine import TaskStatus
from ..joiners.service import Planner, audit
from ..settings import Settings
from .outbox import enqueue
from .policy import IST
from .recipients import recipients

ACTOR = "agent"
JOB = "fixed_step"
LOOKAHEAD = timedelta(hours=36)
LATE_LIMIT = timedelta(hours=2)
EARLY_SLACK = timedelta(minutes=1)
FORGET_AFTER = timedelta(days=1)  # the sweep stops looking at a step this long after it

# Plain wording until the ADK agent writes the text. {first} = the joiner's first name.
TEXT = {
    "ONB-016": (
        "Welcome to BigStep, {first}!",
        "Hi {first}, welcome to your first day at BigStep! Today you will meet your team "
        "and buddies, get your laptop set up and join a few short sessions. We are glad "
        "to have you.",
    ),
    "ONB-017": (
        "Has your laptop arrived?",
        "Hi {first}, has your laptop arrived? Please answer yes or no.",
    ),
    "ONB-038": (
        "Your first-day checklist",
        "Hi {first}, before you finish today please: update your LinkedIn profile, add a "
        "profile photo, set up your email signature and install the phone apps.",
    ),
}


def step_at(task: Task, due_on: date | None) -> datetime | None:
    if task.timing.time is None or due_on is None:
        return None
    return datetime.combine(due_on, time.fromisoformat(task.timing.time), IST)


def run_name(joiner_id: int, code: str, at: datetime) -> str:
    return f"run-j{joiner_id}-{code}-{int(at.timestamp())}"


def run_path(joiner_id: int, code: str, at: datetime) -> str:
    return f"/tasks/run/{joiner_id}/{code}?at={int(at.timestamp())}"


@dataclass(frozen=True)
class StepResult:
    outcome: str  # ran | done | early | missed | stale | inactive | disabled ...
    detail: str = ""
    outbox_ids: tuple[int, ...] = ()
    retry: bool = False  # True: answer 503 so Cloud Tasks calls again


def run_step(
    s: Session,
    planner: Planner,
    settings: Settings,
    now: datetime,
    joiner_id: int,
    code: str,
    at_epoch: int,
) -> StepResult:
    """Run one fixed-time step. Commits."""
    if not settings.enabled:
        return StepResult("disabled")
    j = s.get(Joiner, joiner_id, options=[selectinload(Joiner.tasks)])
    if j is None:
        return StepResult("missing", f"joiner {joiner_id}")
    if j.status != JoinerStatus.ACTIVE:
        return StepResult("inactive", j.status.value)
    task = next((t for t in planner.catalog.active if t.code == code.upper()), None)
    if task is None or task.timing.time is None:
        return StepResult("not_a_fixed_step", code)
    inst = next((t for t in j.tasks if t.task_code == task.code), None)
    if inst is None or not inst.applicable:
        return StepResult("not_applicable", task.code)
    at = step_at(task, inst.due_on)
    if at is None or int(at.timestamp()) != at_epoch:
        return StepResult("stale", f"now planned for {at.isoformat() if at else 'no date'}")
    if inst.status == TaskStatus.COMPLETED:
        return StepResult("done", "task already completed")
    if now < at - EARLY_SLACK:
        return StepResult("early", at.isoformat(), retry=True)

    late = now > at + LATE_LIMIT
    if not _claim(s, f"run|j{j.id}|{task.code}|{at_epoch}", "missed" if late else "ran"):
        s.rollback()
        return StepResult("done", "already run")
    if late:
        audit(
            s,
            ACTOR,
            "task_instance",
            inst.id,
            "step_missed",
            {"code": task.code, "at": at.isoformat(), "now": now.isoformat()},
        )
        s.commit()
        return StepResult("missed", f"more than {LATE_LIMIT} after {at.isoformat()}")

    if task.execution == Execution.AGENT_PREPARES:
        ids = _draft_for_approval(s, j, inst, task, now, settings)
    else:
        ids = _send_to_joiner(s, j, inst, task, now, settings, at)
    audit(
        s,
        ACTOR,
        "task_instance",
        inst.id,
        "step_run",
        {"code": task.code, "at": at.isoformat(), "status": inst.status.value, "outbox": ids},
    )
    s.commit()
    return StepResult("ran", inst.status.value, tuple(ids))


def _claim(s: Session, key: str, status: str) -> bool:
    new = s.execute(
        insert(JobRun)
        .values(job=JOB, period_key=key, status=status)
        .on_conflict_do_nothing(index_elements=["period_key"])
        .returning(JobRun.id)
    ).scalar_one_or_none()
    return new is not None


def _text(task: Task, j: Joiner) -> tuple[str, str]:
    subject, body = TEXT.get(task.code, (task.name, task.agent_action))
    first = j.name.split()[0]
    return subject.format(first=first), body.format(first=first)


def _send_to_joiner(s, j: Joiner, inst: TaskInstance, task: Task, now, settings, at) -> list[int]:
    roles = ("new_joiner",) if "new_joiner" in task.to else task.to
    subject, body = _text(task, j)
    ids = []
    for role in roles:
        for rc in recipients(s, j, role, now.astimezone(IST).date(), settings):
            payload = {"subject": subject, "body": body, "task": task.code, "kind": "step"}
            if task.outcomes:
                payload["answers"] = list(task.outcomes)
                payload["answer_path"] = f"/api/joiners/{j.id}/tasks/{task.code}/outcome"
            row = enqueue(
                s,
                key=f"j{j.id}|{task.code}|step|{at.date().isoformat()}|{rc.address.lower()}",
                channel=rc.channel,
                audience=rc.audience,
                recipient=rc.address,
                payload=payload,
                send_after=now,
                actor=ACTOR,
                joiner_id=j.id,
                task_instance_id=inst.id,
                exempt=rc.audience == Audience.JOINER,
            )
            if row is not None:
                ids.append(row.id)
    if task.outcomes:
        inst.status = TaskStatus.IN_PROGRESS
    else:
        inst.status = TaskStatus.COMPLETED
        inst.completed_on = now.astimezone(IST).date()
        inst.completed_at = now
        inst.completed_by = ACTOR
    return ids


def _draft_for_approval(s, j: Joiner, inst: TaskInstance, task: Task, now, settings) -> list[int]:
    today = now.astimezone(IST).date()
    subject, body = _text(task, j)
    to = [rc.address for rc in recipients(s, j, "new_joiner", today, settings)]
    approver_role = task.approver[0]
    approver = s.scalar(
        select(Person).where(Person.roles.contains([approver_role])).order_by(Person.id)
    )
    approval = Approval(
        task_instance_id=inst.id,
        approver_id=approver.id if approver else None,
        kind="draft",
        draft={"subject": subject, "body": body, "to": to, "approver_role": approver_role},
    )
    s.add(approval)
    s.flush()
    ids = []
    card = (
        review_card(
            approval.id,
            title=task.name,
            joiner=j.name,
            subject=subject,
            body=body,
            router_url=settings.chat_router_url,
            app_id=settings.chat_app_id,
        )
        if settings.chat_router_url
        else None
    )
    for role in task.approver:
        for rc in recipients(s, j, role, today, settings):
            payload = {
                "subject": f"Please review: {task.name} for {j.name}",
                "body": (
                    f"The agent has drafted '{task.name}' for {j.name}. It goes to "
                    f"{j.name} once you approve it, in Chat (HR Assistant) or on the "
                    f"dashboard (approval {approval.id}).\n\n--- Draft ---\n{subject}\n\n{body}"
                ),
                "task": task.code,
                "kind": "review",
                "approval_id": approval.id,
            }
            if card and rc.channel == Channel.CHAT:
                payload["cards"] = card
            row = enqueue(
                s,
                key=f"j{j.id}|{task.code}|review|{approval.id}|{rc.address.lower()}",
                channel=rc.channel,
                audience=rc.audience,
                recipient=rc.address,
                payload=payload,
                send_after=now,
                actor=ACTOR,
                joiner_id=j.id,
                task_instance_id=inst.id,
            )
            if row is not None:
                ids.append(row.id)
    inst.status = TaskStatus.WAITING_FOR_APPROVAL
    return ids


@dataclass
class StepSweep:
    scheduled: list[str] = field(default_factory=list)  # Cloud Task names booked
    ran: dict[str, str] = field(default_factory=dict)  # "j1 ONB-016" -> outcome
    outbox_ids: list[int] = field(default_factory=list)


def sweep_steps(
    s: Session, planner: Planner, settings: Settings, queue: TaskQueue, now: datetime
) -> StepSweep:
    """Book Cloud Tasks for steps in the next LOOKAHEAD; run any whose time has passed."""
    out = StepSweep()
    timed = {t.code: t for t in planner.catalog.active if t.timing.time}
    due = []
    joiners = s.scalars(
        select(Joiner)
        .options(selectinload(Joiner.tasks))
        .where(Joiner.status == JoinerStatus.ACTIVE)
        .order_by(Joiner.id)
    ).all()
    for j in joiners:
        for inst in j.tasks:
            task = timed.get(inst.task_code)
            if task is None or not inst.applicable or inst.status == TaskStatus.COMPLETED:
                continue
            at = step_at(task, inst.due_on)
            if at is None:
                continue
            if now < at <= now + LOOKAHEAD:
                if queue.schedule(run_name(j.id, task.code, at), run_path(j.id, task.code, at), at):
                    out.scheduled.append(run_name(j.id, task.code, at))
            elif at <= now <= at + FORGET_AFTER:
                due.append((j.id, task.code, int(at.timestamp())))
    for jid, code, epoch in due:
        r = run_step(s, planner, settings, now, jid, code, epoch)
        if r.outcome != "done":
            out.ran[f"j{jid} {code}"] = r.outcome
        out.outbox_ids += r.outbox_ids
    return out
