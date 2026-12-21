"""The sweep: turns the catalog's reminder rules into outbox rows (flow B).

Cloud Scheduler calls ``POST /jobs/sweep`` every few minutes. For every
active joiner and every open, applicable task it works out what is due *now*:

- the standard escalation (RULE-02, ``escalation`` in config/rules.yaml):
  the owner on the due date, owner + Pratishtha at 1 working day late,
  Pratishtha + Shweta at 2 or more. Each step goes once per due date.
- the task's own ``follow_up`` entries (days after sent, days before joining,
  on the due date, every N days, before a session, on an answer).

Each message becomes an outbox row with a key that names the joiner, task, rule,
occasion and recipient, so the sweep can run any number of times and each
message is queued once. The dispatcher then applies quiet hours, the daily cap,
shadow mode and the pilot list.

Rules:
- Day-based reminders are queued on their day from reminder_time (10:00 IST, rules.yaml),
  so nobody gets one at 1 AM; a day the sweep never ran is not caught up.
- "Days after sent" and "every N days" count from the agent's first message: the
  due date, or lead_days before it when the task's first action starts early. If
  such a day falls on a weekend or holiday it moves to the next working day; "days
  before joining" moves to the working day before, like due dates.
- On the due date the owner is not reminded for ``agent_does_it`` tasks (the agent
  does those itself) nor for fixed-time steps (the step itself goes that day, see
  actions.py). The late steps still go.
- Session reminders need the task's ``session_at`` (set when the invite is booked).
  A task the agent finishes by sending the invite (ONB-041 ...) is done before its
  session, so its session reminder still goes; other tasks' only while open.
- An answer (``on_outcome``) alert goes even if the task is then marked done; one
  with ``after_minutes`` only if the answer is unchanged and the task still open.
  For a timed step the minutes count from the step's time (2 hours after the 10:30
  laptop check = 12:30), else from the answer.
- A task done once for a group (a ``shared`` action: group sessions, the welcome post,
  actions.py): staff get one reminder per occasion for the whole group (the same
  session, or the same due date), naming everyone in it; each joiner gets their own.
- RULE-04 ("last days before joining", HR 2026-12-15): in the last
  ``days_before_doj`` working days before joining, a pre-joining task's ``every_days``
  reminder comes twice as often (every 2 days -> daily; never less than daily),
  still counted from the first message. Off while the rule is disabled.
- A joiner added late (``tracked_from``, joiners/service.py ``before_agent``): a step
  due before the agent took them on gets no ladder and no day-based follow-up, so
  nobody is told about weeks of "late" steps at once. Pratishtha gets one list of
  those still open instead (``catch_up``), once per ``tracked_from``. Answers and
  session reminders still go: they are about something that happens now.

Safety net: a row still pending STALE_AFTER past its send time (its Cloud Task
was lost) gets a fresh Cloud Task. Dispatching a row twice is harmless.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..catalog.schema import (
    PERSON_ROLES,
    ActionKind,
    DoneWhen,
    Execution,
    FollowUp,
    Rules,
    Severity,
    Task,
)
from ..clients import TaskQueue
from ..db import Audience, Joiner, JoinerStatus, Outbox, TaskInstance
from ..engine import TaskStatus, WorkCalendar
from ..joiners.service import Planner, audit, before_agent
from ..settings import Settings
from ..ui import role_label
from .actions import sweep_actions
from .outbox import dispatch_path, due_pending, enqueue, schedule, task_name
from .policy import IST
from .recipients import recipients
from .texts import names

ACTOR = "sweep"
STALE_AFTER = timedelta(minutes=10)
NOT_MESSAGED = frozenset({"hr_ai_agent"})  # the agent does not remind itself


# ---- what is due (pure) --------------------------------------------------------


@dataclass(frozen=True)
class TaskView:
    """The task-instance facts the planner needs."""

    due_on: date | None
    status: TaskStatus = TaskStatus.NOT_STARTED
    outcome: str | None = None
    outcome_at: datetime | None = None
    session_at: datetime | None = None
    before_agent: bool = False  # due before the agent took the joiner on: HR's to settle


@dataclass(frozen=True)
class Reminder:
    kind: str  # "escalation:on_due" or "follow_up:<n>:<trigger>"
    ref: str  # the occasion: a date or a time, so a later occasion is a new message
    roles: tuple[str, ...]
    severity: Severity
    detail: dict = field(default_factory=dict)


def reminders_due(
    task: Task,
    view: TaskView,
    *,
    doj: date,
    now: datetime,
    cal: WorkCalendar,
    rules: Rules,
    reminder_time: time,
) -> list[Reminder]:
    local = now.astimezone(IST)
    today = local.date()
    day_open = local.time() >= reminder_time
    is_open = view.status != TaskStatus.COMPLETED
    due = view.due_on
    out: list[Reminder] = []
    chase = not view.before_agent  # a step from before the agent is in HR's list instead

    # RULE-02, the standard ladder
    if chase and is_open and due is not None and day_open:
        ladder = rules.escalation
        late = cal.working_days_between(due, today)
        if today == due and task.execution != Execution.AGENT_DOES_IT and not task.timing.time:
            out.append(_step("on_due", due, ladder.on_due, task, Severity.NORMAL, 0))
        elif today > due and late == 1:
            out.append(_step("one_day_late", due, ladder.one_day_late, task, Severity.NORMAL, 1))
        elif today > due and late >= 2:
            out.append(
                _step("two_days_late", due, ladder.two_days_late, task, Severity.URGENT, late)
            )

    for n, f in enumerate(task.follow_up):
        kind = f"follow_up:{n}:{f.trigger}"
        roles = f.to or task.to
        r = None
        if f.on_outcome is not None:
            r = _on_outcome(f, task, view, now, is_open, kind, roles)
        elif f.minutes_before_session is not None:
            s = view.session_at
            if (
                (is_open or _done_by_invite(task))
                and s is not None
                and s - timedelta(minutes=f.minutes_before_session) <= now < s
            ):
                r = Reminder(kind, s.isoformat(), roles, f.severity, {"session_at": s})
        elif (
            chase
            and is_open
            and day_open
            and _day_matches(
                _faster(f, task, today, doj, rules, cal), today, due, doj, cal, _lead(task)
            )
        ):
            r = Reminder(kind, today.isoformat(), roles, f.severity, {"due_on": due})
        if r is not None:
            out.append(r)
    return out


def _done_by_invite(task: Task) -> bool:
    """Done once its calendar invite is sent: the session itself is still to come."""
    return task.finish == DoneWhen.SENT and any(a.kind == ActionKind.CALENDAR for a in task.actions)


def _step(name: str, due: date, roles: Iterable[str], task: Task, sev: Severity, late: int):
    who = tuple(task.owner if r == "owner" else r for r in roles)
    return Reminder(
        f"escalation:{name}", due.isoformat(), who, sev, {"due_on": due, "days_late": late}
    )


def _on_outcome(f: FollowUp, task: Task, v: TaskView, now: datetime, is_open: bool, kind, roles):
    if v.outcome != f.on_outcome or v.outcome_at is None:
        return None
    if f.after_minutes is not None and (
        not is_open or now < _since(task, v) + timedelta(minutes=f.after_minutes)
    ):
        return None
    return Reminder(kind, v.outcome_at.isoformat(), roles, f.severity, {"outcome": v.outcome})


def _faster(f: FollowUp, task: Task, today: date, doj: date, rules: Rules, cal) -> FollowUp:
    """RULE-04: halve a pre-joining task's every_days in the last days before joining."""
    if f.every_days is None or not rules.last_days_before_joining.applies(
        task.stage, today, doj, cal
    ):
        return f
    return f.model_copy(update={"every_days": max(1, f.every_days // 2)})


def _since(task: Task, v: TaskView) -> datetime:
    """Where after_minutes counts from: a timed step's own time (ONB-017's 10:30
    laptop check, confirmed 2026-12-15), else the moment the answer came in."""
    if task.timing.time and v.due_on is not None:
        return datetime.combine(v.due_on, time.fromisoformat(task.timing.time), IST)
    return v.outcome_at


def _lead(task: Task) -> int:
    """Days before the due date the agent's first message goes (its first action)."""
    return task.actions[0].lead_days if task.actions else 0


def _day_matches(f: FollowUp, today: date, due: date | None, doj: date, cal, lead: int = 0) -> bool:
    if f.days_before_doj is not None:
        return any(cal.on_or_before(doj - timedelta(days=n)) == today for n in f.days_before_doj)
    if due is None:
        return False  # counted from the first message, which needs a date
    if f.on_due:
        return today == due
    sent = cal.on_or_before(due - timedelta(days=lead)) if lead else due
    if f.days_after_sent is not None:
        return any(cal.on_or_after(sent + timedelta(days=n)) == today for n in f.days_after_sent)
    if f.every_days is not None:
        last = (today - sent).days // f.every_days + 1
        return any(
            cal.on_or_after(sent + timedelta(days=k * f.every_days)) == today
            for k in range(1, last + 1)
        )
    return False


# ---- the sweep -----------------------------------------------------------------


@dataclass
class PlanResult:
    queued: list[int] = field(default_factory=list)  # outbox ids
    unresolved: list[str] = field(default_factory=list)  # "j12 ONB-007 mentor"
    disabled: bool = False
    rescheduled: list[int] = field(default_factory=list)  # lost Cloud Tasks re-made
    steps_scheduled: list[str] = field(default_factory=list)  # fixed-time steps booked
    steps_run: dict[str, str] = field(default_factory=dict)  # actions run: "j1 ONB-004" -> ran
    waiting: dict[str, list[str]] = field(default_factory=dict)  # actions held up, and why


def plan_reminders(
    s: Session,
    planner: Planner,
    settings: Settings,
    now: datetime,
    *,
    joiner_id: int | None = None,
) -> PlanResult:
    """Queue every reminder due now. Does not commit; call schedule_queued after."""
    result = PlanResult()
    if not settings.enabled:
        result.disabled = True
        return result
    today = now.astimezone(IST).date()
    q = (
        select(Joiner)
        .options(selectinload(Joiner.tasks))
        .where(Joiner.status == JoinerStatus.ACTIVE)
        .order_by(Joiner.id)
    )
    if joiner_id is not None:
        q = q.where(Joiner.id == joiner_id)
    codes = {t.code: t for t in planner.catalog.active}
    for j in s.scalars(q):
        _queue_catch_up(s, j, codes, today, now, settings, result)
        for inst in j.tasks:
            task = codes.get(inst.task_code)
            if task is None or not inst.applicable:
                continue
            due = reminders_due(
                task,
                _view(j, inst),
                doj=j.doj,
                now=now,
                cal=planner.calendar,
                rules=planner.catalog.rules,
                reminder_time=settings.reminder_time,
            )
            for r in due:
                _queue(s, j, inst, task, r, today, now, settings, result)
    return result


def _queue(s, j: Joiner, inst: TaskInstance, task: Task, r: Reminder, today, now, settings, res):
    for role in dict.fromkeys(r.roles):  # keep order, drop repeats
        if role in NOT_MESSAGED or role not in PERSON_ROLES:
            continue
        to = recipients(s, j, role, today, settings)
        if not to:
            res.unresolved.append(f"j{j.id} {task.code} {role}")
            continue
        for rc in to:
            key = f"j{j.id}|{task.code}|{r.kind}|{r.ref}|{rc.address.lower()}"
            who = None
            if task.grouped and rc.audience == Audience.STAFF:
                key = f"grp|{task.code}|{r.kind}|{r.ref}|{rc.address.lower()}"
                who = names(_group_names(s, task, r))
            subject, body = message_text(task, j, r, rc.audience, who)
            row = enqueue(
                s,
                key=key,
                channel=rc.channel,
                audience=rc.audience,
                recipient=rc.address,
                payload={
                    "subject": subject,
                    "body": body,
                    "task": task.code,
                    "kind": r.kind,
                    "severity": r.severity.value,
                    "role": role,
                },
                send_after=now,
                actor=ACTOR,
                joiner_id=j.id,
                task_instance_id=inst.id,
                # Held to the next day by the cap, it would arrive after the session.
                exempt=r.kind.endswith(":minutes_before_session"),
            )
            if row is not None:
                res.queued.append(row.id)


def catch_up_steps(j: Joiner, codes: dict[str, Task]) -> list[tuple[Task, TaskInstance]]:
    """The joiner's open steps that were due before the agent took them on, by due date."""
    rows = [
        (codes[i.task_code], i)
        for i in j.tasks
        if i.task_code in codes
        and i.applicable
        and i.status != TaskStatus.COMPLETED
        and before_agent(j, i)
    ]
    return sorted(rows, key=lambda r: (r[1].due_on, r[0].code))


def _queue_catch_up(s, j: Joiner, codes, today: date, now: datetime, settings, res) -> None:
    """One list to Pratishtha of the steps the agent will not do or chase (added late)."""
    steps = catch_up_steps(j, codes)
    if not steps:
        return
    to = recipients(s, j, "pratishtha", today, settings)
    if not to:
        res.unresolved.append(f"j{j.id} catch_up pratishtha")
        return
    subject, body = catch_up_text(j, steps, settings.dashboard_url)
    for rc in to:
        row = enqueue(
            s,
            key=f"j{j.id}|catch_up|{j.tracked_from.isoformat()}|{rc.address.lower()}",
            channel=rc.channel,
            audience=rc.audience,
            recipient=rc.address,
            payload={
                "subject": subject,
                "body": body,
                "kind": "catch_up",
                "severity": Severity.NORMAL.value,
                "role": "pratishtha",
                "tasks": [t.code for t, _ in steps],
            },
            send_after=now,
            actor=ACTOR,
            joiner_id=j.id,
        )
        if row is not None:
            res.queued.append(row.id)


def _group_names(s: Session, task: Task, r: Reminder) -> list[str]:
    """Who a staff reminder about a group session is for: everyone in that session,
    or everyone whose step is open and due on the same day (and the agent's to chase)."""
    q = (
        select(Joiner)
        .join(TaskInstance, TaskInstance.joiner_id == Joiner.id)
        .where(
            TaskInstance.task_code == task.code,
            TaskInstance.applicable.is_(True),
            Joiner.status == JoinerStatus.ACTIVE,
        )
        .order_by(Joiner.doj, Joiner.name, Joiner.id)
    )
    if "session_at" in r.detail:
        q = q.where(TaskInstance.session_at == r.detail["session_at"])
    else:
        q = q.where(
            TaskInstance.due_on == r.detail.get("due_on"),
            TaskInstance.status != TaskStatus.COMPLETED,
            (Joiner.tracked_from.is_(None)) | (TaskInstance.due_on >= Joiner.tracked_from),
        )
    return [jj.name for jj in s.scalars(q)]


def schedule_queued(s: Session, queue: TaskQueue, ids: Iterable[int]) -> None:
    """After the rows are committed: one Cloud Task each, then record the task names."""
    for oid in ids:
        row = s.get(Outbox, oid)
        if row is not None and row.cloud_task_name is None:
            schedule(queue, row)
    s.commit()


def run_sweep(
    s: Session,
    planner: Planner,
    settings: Settings,
    queue: TaskQueue,
    now: datetime,
    *,
    joiner_id: int | None = None,
) -> PlanResult:
    result = plan_reminders(s, planner, settings, now, joiner_id=joiner_id)
    if result.unresolved:
        audit(s, ACTOR, "sweep", now.isoformat(), "unresolved", {"missing": result.unresolved})
    s.commit()
    schedule_queued(s, queue, result.queued)
    if not result.disabled:
        steps = sweep_actions(s, planner, settings, queue, now)
        result.steps_scheduled, result.steps_run = steps.scheduled, steps.ran
        result.waiting = steps.waiting
        schedule_queued(s, queue, steps.outbox_ids)
        result.queued += steps.outbox_ids
        result.rescheduled = reschedule_stale(s, queue, now)
    return result


def reschedule_stale(s: Session, queue: TaskQueue, now: datetime) -> list[int]:
    """Give pending rows whose send time passed STALE_AFTER ago a new Cloud Task."""
    done = []
    for row in due_pending(s, now - STALE_AFTER):
        name = task_name(row.id, now)
        if queue.schedule(name, dispatch_path(row.id), now):
            row.cloud_task_name = name
            done.append(row.id)
    if done:
        audit(s, ACTOR, "sweep", now.isoformat(), "rescheduled", {"outbox_ids": done})
    s.commit()
    return done


def _view(j: Joiner, inst: TaskInstance) -> TaskView:
    return TaskView(
        inst.due_on,
        inst.status,
        inst.outcome,
        inst.outcome_at,
        inst.session_at,
        before_agent(j, inst),
    )


# ---- wording (the ADK agent will write the real text later) --------------------

_PREFIX = {Severity.NORMAL: "Reminder", Severity.URGENT: "Urgent", Severity.SERIOUS: "Serious"}


def message_text(
    task: Task, j: Joiner, r: Reminder, audience: Audience, who: str | None = None
) -> tuple[str, str]:
    """`who`: the joiners a staff reminder is about (a group session), default j."""
    subject = f"{_PREFIX[r.severity]}: {task.name}"
    whose = "" if audience == Audience.JOINER else f" for {who or j.name}"
    d = r.detail
    due = d.get("due_on")
    if r.kind == "escalation:on_due":
        body = f"'{task.name}'{whose} is due today ({due:%d %b %Y})."
    elif r.kind.startswith("escalation:"):
        n = d["days_late"]
        body = (
            f"'{task.name}'{whose} was due on {due:%d %b %Y} and is "
            f"{n} working day{'s' if n != 1 else ''} late."
        )
    elif "outcome" in d:
        body = f"{j.name} answered '{d['outcome']}' on '{task.name}'. Please act on it."
    elif "session_at" in d:
        body = f"'{task.name}'{whose} starts at {d['session_at'].astimezone(IST):%H:%M} IST."
    else:
        body = f"'{task.name}'{whose} is still open." + (
            f" It was due on {due:%d %b %Y}." if due and due < _ref_date(r) else ""
        )
    return subject, body


def catch_up_text(
    j: Joiner, steps: list[tuple[Task, TaskInstance]], dashboard_url: str = ""
) -> tuple[str, str]:
    n = len(steps)
    lines = [
        f"- {t.code} {t.name} ({role_label(t.owner)}, due {i.due_on:%d %b %Y})" for t, i in steps
    ]
    link = f"{dashboard_url.rstrip('/')}/joiners/{j.id}" if dashboard_url else "the dashboard"
    subject = f"{j.name}: {n} step{'s' if n != 1 else ''} from before the agent started"
    body = (
        f"{j.name} (joining {j.doj:%d %b %Y}) was added on {j.tracked_from:%d %b %Y}. "
        f"{n} step{'s were' if n != 1 else ' was'} due before that and "
        f"{'are' if n != 1 else 'is'} still open:\n\n"
        + "\n".join(lines)
        + "\n\nThe agent will not do or chase these, and the steps after them do not "
        f"wait for them. Please mark each one done in {link} once it is settled. If the "
        "agent should do and chase them after all, press 'Let the agent do them too' there."
    )
    return subject, body


def _ref_date(r: Reminder) -> date:
    return date.fromisoformat(r.ref[:10])
