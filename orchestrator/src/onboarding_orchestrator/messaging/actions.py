"""The agent's own actions (config/tasks.yaml `actions`; docs/ARCHITECTURE.md flow C).

For every open, applicable task with actions, each action is evaluated:

- done        the task is completed
- ran         already run (a job_runs row per joiner, task, action and phase)
- scheduled   its time has not come: the due date (minus lead_days) at the task's time
              or reminder_time (rules.yaml); an undated task waits for doj_offset or runs at once
- waiting     a task it depends on is open, an earlier draft is not approved, or a
              value it needs is unknown (a person, a link, a space id ...): `reasons`
- due         ready: the sweep (or Cloud Tasks, for timed steps) runs it now
- missed      a timed step (10:00 welcome ...) more than LATE_LIMIT late: not sent
- skipped     not needed: its skip_if_done task is done
- earlier     due before the agent took the joiner on (a joiner added late,
              ``tracked_from``): left to HR, never run. Tasks that depend on it do not
              wait for it, and it is not in anyone's group session or welcome post.

Running an action writes outbox rows (messages and Google writes alike), so every
send is once-only, shadow-mode aware and retried by the dispatcher. A draft becomes
an approval; a calendar action first asks the owner for a time, then invites.

A shared calendar action (``shared: true``: Vidit's vision session ...) is one group
session for many joiners. The host gets one request a day listing everyone still
waiting, one time set on the dashboard is used for all of them (joiners/service.py),
and there is one meeting: each joiner's invite row carries the whole group as
attendees, keyed by that list, so ten joiners make one calendar write, not ten. A
joiner who comes later joins the next session already booked, without a new request.

A shared draft (ONB-013, the welcome post) is one draft and one approval for everyone
joining the same day whose draft is due: the group text when there are two or more,
the usual text for one. A shared chat_post posts each approved draft once, so a
group gets one post; `notify` then tells Pratishtha to add the photo in its thread.

When the task is done depends on `done_when` (Task.finish): sent, an answer, Done
pressed, fields filled in, approved or signed.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, selectinload

from ..approvals import cards
from ..catalog.schema import PERSON_ROLES, Action, ActionKind, AppliesTo, DoneWhen, HrmsOp, Task
from ..clients import TaskQueue, ask, get_agent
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
from ..engine import TaskStatus, WorkMode
from ..joiners.service import Planner, audit, before_agent
from ..settings import Settings
from .outbox import enqueue
from .policy import IST
from .recipients import Recipient, emails, recipients
from .texts import Messages, context, get_messages, joiner_line, names, render, welcome_line

ACTOR = "agent"
JOB = "action"
LOOKAHEAD = timedelta(hours=36)
LATE_LIMIT = timedelta(hours=2)
EARLY_SLACK = timedelta(minutes=1)
NOT_MESSAGED = frozenset({"hr_ai_agent"})
EVENT_OUTCOMES = frozenset({"concern_found"})  # set by an event, never a button


# ---- timing ----------------------------------------------------------------------


def action_at(task: Task, a: Action, inst: TaskInstance, doj: date, planner: Planner, settings):
    """When the action is meant to run (IST), or None: as soon as it can."""
    tm = time.fromisoformat(task.timing.time) if task.timing.time else settings.reminder_time
    if inst.due_on is not None:
        day = inst.due_on - timedelta(days=a.lead_days)
        if a.lead_days:
            day = planner.calendar.on_or_before(day)
        return datetime.combine(day, tm, IST)
    if a.doj_offset is not None:
        return datetime.combine(doj + timedelta(days=a.doj_offset), tm, IST)
    return None


def step_at(task: Task, due_on: date | None) -> datetime | None:
    """A timed step's exact time (tasks with a `time`: 10:00 welcome ...)."""
    if task.timing.time is None or due_on is None:
        return None
    return datetime.combine(due_on, time.fromisoformat(task.timing.time), IST)


def run_name(joiner_id: int, code: str, at: datetime) -> str:
    return f"run-j{joiner_id}-{code}-{int(at.timestamp())}"


def run_path(joiner_id: int, code: str, at: datetime) -> str:
    return f"/tasks/run/{joiner_id}/{code}?at={int(at.timestamp())}"


# ---- evaluation ------------------------------------------------------------------


@dataclass
class Plan:
    """What running the action does."""

    rows: list[dict[str, Any]] = field(default_factory=list)  # enqueue() arguments
    draft: dict[str, Any] | None = None  # create an approval with this draft
    reviews: list[tuple[Recipient, dict[str, Any]]] = field(default_factory=list)
    session_at: datetime | None = None  # set this session time first (default_time)
    group: list[tuple[Joiner, TaskInstance]] = field(default_factory=list)  # shared draft


@dataclass
class ActionState:
    code: str
    index: int
    kind: str
    state: str  # done | ran | scheduled | waiting | due | missed | skipped | earlier
    at: datetime | None = None
    reasons: list[str] = field(default_factory=list)
    phase: str = "run"
    plan: Plan | None = None

    @property
    def key(self) -> str:
        return f"{self.code}|{self.index}|{self.phase}"


@dataclass
class Env:
    """What evaluation needs, loaded once per sweep."""

    s: Session
    planner: Planner
    settings: Settings
    messages: Messages
    now: datetime
    ran: dict[str, str]  # job_runs key (without the joiner prefix) -> ran | missed

    @property
    def today(self) -> date:
        return self.now.astimezone(IST).date()


def _claimed(s: Session, j: Joiner) -> dict[str, str]:
    prefix = f"act|j{j.id}|"
    rows = s.execute(
        select(JobRun.period_key, JobRun.status).where(
            JobRun.period_key.startswith(prefix, autoescape=True)
        )
    )
    return {k.removeprefix(prefix): status for k, status in rows}


def evaluate(env: Env, j: Joiner, inst: TaskInstance, task: Task) -> list[ActionState]:
    if not task.actions or not inst.applicable:
        return []
    if inst.status == TaskStatus.COMPLETED:
        return [ActionState(task.code, i, a.kind.value, "done") for i, a in enumerate(task.actions)]
    if before_agent(j, inst):
        return [
            ActionState(task.code, i, a.kind.value, "earlier") for i, a in enumerate(task.actions)
        ]
    deps = open_deps(j, task.depends_on)
    out = []
    draft_open = False
    for i, a in enumerate(task.actions):
        st = _evaluate_one(env, j, inst, task, i, a, deps, draft_open)
        out.append(st)
        if a.kind == ActionKind.DRAFT and _approved(env.s, inst) is None:
            draft_open = True
    return out


def open_deps(j: Joiner, codes) -> list[str]:
    """The tasks among `codes` the joiner still has to finish first. One due before the
    agent took the joiner on is HR's to settle and holds nothing up."""
    tasks = {t.task_code: t for t in j.tasks}
    return [
        d
        for d in codes
        if d in tasks
        and tasks[d].applicable
        and tasks[d].status != TaskStatus.COMPLETED
        and not before_agent(j, tasks[d])
    ]


def _evaluate_one(env: Env, j, inst, task: Task, i: int, a: Action, deps, draft_open):
    st = ActionState(task.code, i, a.kind.value, "waiting")
    if a.kind == ActionKind.CALENDAR:
        st.phase = _calendar_phase(env, j, inst, task, a)
    if st.key in env.ran:
        st.state = env.ran[st.key]  # ran | missed
        if a.kind == ActionKind.CALENDAR and st.phase == "ask":
            st.state, st.reasons = "waiting", ["waiting for a session time"]
        return st
    st.at = action_at(task, a, inst, j.doj, env.planner, env.settings)
    if st.at is not None and env.now < st.at - (EARLY_SLACK if task.timing.time else timedelta()):
        st.state = "scheduled"
        return st
    if task.timing.time and st.at is not None and env.now > st.at + LATE_LIMIT:
        st.state = "missed"
        return st
    if a.skip_if_done:
        other = next((t for t in j.tasks if t.task_code == a.skip_if_done), None)
        if other is not None and other.status == TaskStatus.COMPLETED:
            st.state, st.reasons = "skipped", [f"not needed: {a.skip_if_done} is done"]
            return st
    if deps and not (a.ignore_deps or task.timing.time):
        st.reasons = [f"waiting for {d}" for d in deps]
        return st
    if draft_open:
        st.reasons = ["waiting for the draft to be approved"]
        return st
    plan, reasons = _plan(env, j, inst, task, i, a, st.phase)
    if reasons:
        st.reasons = reasons
        return st
    st.state, st.plan = "due", plan
    return st


def _calendar_phase(env: Env, j, inst, task: Task, a: Action) -> str:
    session = _session_start(env, j, inst, task, a)
    return f"invite{int(session.timestamp())}" if session is not None else "ask"


def _default_start(inst: TaskInstance, a: Action) -> datetime | None:
    if a.default_time and inst.due_on is not None:
        return datetime.combine(inst.due_on, time.fromisoformat(a.default_time), IST)
    return None


def _session_start(env: Env, j, inst, task: Task, a: Action) -> datetime | None:
    """The session's start: set by HR, else default_time, else (shared) the next
    group session already booked that is on or after the joining date."""
    start = inst.session_at or _default_start(inst, a)
    if start is None and a.shared:
        start = _upcoming(env, task.code, j)
    return start


# ---- group sessions (shared calendar actions) ----------------------------------------


def _group_rows(env: Env, code: str) -> list[tuple[TaskInstance, Joiner]]:
    """Every active joiner's applicable instance of the task, in joining order (not
    those due before the agent took the joiner on: HR settles them)."""
    q = (
        select(TaskInstance, Joiner)
        .join(Joiner, TaskInstance.joiner_id == Joiner.id)
        .where(
            TaskInstance.task_code == code,
            TaskInstance.applicable.is_(True),
            Joiner.status == JoinerStatus.ACTIVE,
        )
        .order_by(Joiner.doj, Joiner.name, Joiner.id)
    )
    return [(i, jj) for i, jj in env.s.execute(q) if not before_agent(jj, i)]


def _time_come(env: Env, task: Task, a: Action, inst: TaskInstance, jj: Joiner) -> bool:
    at = action_at(task, a, inst, jj.doj, env.planner, env.settings)
    return at is None or env.now >= at


def _upcoming(env: Env, code: str, j: Joiner) -> datetime | None:
    """The next booked group session a newly due joiner can still join."""
    q = (
        select(TaskInstance.session_at)
        .join(Joiner, TaskInstance.joiner_id == Joiner.id)
        .where(
            TaskInstance.task_code == code,
            TaskInstance.applicable.is_(True),
            TaskInstance.joiner_id != j.id,
            TaskInstance.session_at > max(env.now, datetime.combine(j.doj, time(), IST)),
            Joiner.status == JoinerStatus.ACTIVE,
        )
        .order_by(TaskInstance.session_at)
        .limit(1)
    )
    return env.s.scalar(q)


def _waiting_for_time(env: Env, task: Task, a: Action, j: Joiner) -> list[Joiner]:
    """Joiners whose turn has come and who have no session yet (j always included)."""
    out = []
    for i, jj in _group_rows(env, task.code):
        if jj.id == j.id or (
            i.status != TaskStatus.COMPLETED
            and _session_start(env, jj, i, task, a) is None
            and _time_come(env, task, a, i, jj)
        ):
            out.append(jj)
    return out


def _in_session(env: Env, task: Task, a: Action, j: Joiner, start: datetime) -> list[Joiner]:
    """Everyone in the session that starts at `start` (j always included): those
    already booked into it, and those whose default time puts them there today."""
    out = []
    for i, jj in _group_rows(env, task.code):
        if jj.id == j.id:
            out.append(jj)
        elif i.session_at is not None:
            if i.session_at == start:
                out.append(jj)
        elif _default_start(i, a) == start and _time_come(env, task, a, i, jj):
            out.append(jj)
    return out


def _digest(values: list[str]) -> str:
    return hashlib.sha1("|".join(values).encode()).hexdigest()[:12]


def _approved(s: Session, inst: TaskInstance) -> Approval | None:
    return s.scalar(
        select(Approval)
        .where(Approval.task_instance_id == inst.id, Approval.decision == "approve")
        .order_by(Approval.id.desc())
    )


# ---- planning: what each kind sends ----------------------------------------------


def _template_key(env: Env, task: Task, a: Action) -> str:
    if a.template:
        return a.template
    own = f"{task.code}.{a.kind.value}"
    return own if own in env.messages.templates else task.code


def _people_roles(task: Task, a: Action) -> tuple[str, ...]:
    roles = a.to or task.to
    return tuple(r for r in dict.fromkeys(roles) if r in PERSON_ROLES and r not in NOT_MESSAGED)


def _resolve(env: Env, j: Joiner, roles, reasons: list[str]) -> list[tuple[str, Recipient]]:
    out = []
    for role in roles:
        found = recipients(env.s, j, role, env.today, env.settings)
        if not found:
            reasons.append(f"no one set up as {role}")
        out += [(role, r) for r in found]
    return out


def _row(
    j, inst, task, i, phase, rc: Recipient, payload, now, exempt=False, key=None
) -> dict[str, Any]:
    return {
        "key": key or f"j{j.id}|{task.code}|a{i}|{phase}|{rc.address.lower()}",
        "channel": rc.channel,
        "audience": rc.audience,
        "recipient": rc.address,
        "payload": payload,
        "send_after": now,
        "joiner_id": j.id,
        "task_instance_id": inst.id,
        "exempt": exempt,
    }


def _plan(env: Env, j: Joiner, inst, task: Task, i: int, a: Action, phase: str):
    reasons: list[str] = []
    ctx = context(env.s, j, task, inst, env.settings, env.messages)
    for need in a.needs:
        if ctx.get(need) in (None, ""):
            reasons.append(f"missing {need}")
    plan = Plan()
    kind = a.kind
    exempt = task.timing.time is not None  # a fixed-time day-one step (fixed_time_exempt)

    def text(key: str | None = None):
        r = render(env.messages.template(key or _template_key(env, task, a)), ctx)
        reasons.extend(f"missing {m}" for m in r.missing)
        return r

    if kind in (ActionKind.MESSAGE, ActionKind.QUESTION, ActionKind.COLLECT):
        r = text()
        people = _resolve(env, j, _people_roles(task, a), reasons)
        cc = [
            (role, rc)
            for role in (a.cc or task.cc)
            if role in PERSON_ROLES and role not in NOT_MESSAGED
            for rc in recipients(env.s, j, role, env.today, env.settings)
        ]
        answers = list(a.answers or [o for o in task.outcomes if o not in EVENT_OUTCOMES])
        for role, rc in people + cc:
            payload: dict[str, Any] = {"subject": r.subject, "body": r.body, "task": task.code}
            payload["kind"] = kind.value
            if kind == ActionKind.QUESTION:
                payload["answers"] = answers
            card = _card(env, inst, task, kind, r, answers, rc, is_cc=(role, rc) in cc)
            if card:
                payload["cards"] = card
            plan.rows.append(_row(j, inst, task, i, phase, rc, payload, env.now, exempt))
    elif kind == ActionKind.DRAFT:
        group = _same_day(env, task, a, i, j, inst) if a.shared else []
        if len(group) > 1:
            ctx["welcome_list"] = "\n".join(line for _, _, line in group)
            r = text(f"{task.code}.group")
        else:
            r = text()
        to = _resolve(
            env, j, [x for x in _people_roles(task, a) if x not in task.approver], reasons
        )
        reviewers = _resolve(env, j, task.approver, reasons)
        plan.draft = {
            "subject": r.subject,
            "body": r.body,
            "to": [
                {
                    "role": role,
                    "channel": rc.channel.value,
                    "audience": rc.audience.value,
                    "address": rc.address,
                }
                for role, rc in to
            ],
            "approver_roles": list(task.approver),
            "sign": a.sign,
            "exempt": exempt,
            "on_approve_set": dict(a.on_approve_set),
            "on_reject_set": dict(a.on_reject_set),
        }
        if len(group) > 1:
            plan.draft["group"] = [x_inst.id for _, x_inst, _ in group]
            plan.draft["for"] = names([x.name for x, _, _ in group])
            plan.group = [(x, x_inst) for x, x_inst, _ in group if x.id != j.id]
        plan.reviews = [(rc, {}) for _, rc in reviewers]
    elif kind == ActionKind.CALENDAR:
        _plan_calendar(env, j, inst, task, i, a, phase, ctx, plan, reasons, text)
    elif kind == ActionKind.CHAT_POST:
        _plan_chat_post(env, j, inst, task, i, a, plan, reasons, ctx, text)
    elif kind == ActionKind.CHAT_SPACES:
        _plan_chat_spaces(env, j, inst, task, i, a, plan, reasons)
    elif kind == ActionKind.CHAT_SPACE:
        if not j.work_email:
            reasons.append("missing work_email")
        else:
            rc = Recipient(Channel.CHAT_SPACE, Audience.STAFF, j.work_email)
            payload = {
                "display_name": f"Timesheet reminders - {j.name}",
                "member": f"users/{j.work_email}",
                "task": task.code,
            }
            plan.rows.append(_row(j, inst, task, i, phase, rc, payload, env.now))
    elif kind == ActionKind.SHEET_ROW:
        sheet_id = env.settings.sheet(a.sheet)
        if not sheet_id:
            reasons.append(f"missing SHEET_{a.sheet.upper()}_ID")
        else:
            rc = Recipient(Channel.SHEET, Audience.STAFF, sheet_id)
            payload = {"sheet": a.sheet, "match": _sheet_match(j), "values": _sheet_values(ctx, j)}
            plan.rows.append(_row(j, inst, task, i, a.sheet, rc, payload, env.now))
    elif kind == ActionKind.DIRECTORY:
        for need in ("work_email", "designation", "department", "manager_email"):
            if ctx.get(need) in (None, "") and f"missing {need}" not in reasons:
                reasons.append(f"missing {need}")
        if not reasons:
            rc = Recipient(Channel.DIRECTORY, Audience.STAFF, j.work_email)
            payload = {
                "title": j.designation,
                "department": j.department,
                "manager_email": ctx["manager_email"],
                "task": task.code,
            }
            plan.rows.append(_row(j, inst, task, i, phase, rc, payload, env.now))
    elif kind == ActionKind.DRIVE_SAVE:
        _plan_drive(env, j, inst, task, i, a, plan, reasons)
    elif kind == ActionKind.HRMS:
        _plan_hrms(env, j, inst, task, i, a, phase, ctx, plan, reasons)
    return plan, sorted(dict.fromkeys(reasons))


# What each HRMS operation needs to be known before it is sent.
HRMS_NEEDS: dict[HrmsOp, tuple[str, ...]] = {
    HrmsOp.CREATE_EMPLOYEE: ("work_email", "designation", "department", "manager_email"),
    HrmsOp.OPEN_GOALS: ("work_email", "manager_email"),
    HrmsOp.OPEN_PROBATION_REVIEW: ("work_email", "manager_email"),
}


def _plan_hrms(env: Env, j: Joiner, inst, task: Task, i, a: Action, phase, ctx, plan, reasons):
    """One write to the HRMS internal API (clients/hrms.py has the assumed contract)."""
    if not env.settings.hrms_base_url:
        reasons.append("missing HRMS_BASE_URL")
    for need in HRMS_NEEDS[a.op]:
        if ctx.get(need) in (None, "") and f"missing {need}" not in reasons:
            reasons.append(f"missing {need}")
    if reasons:
        return
    data: dict[str, Any] = {
        "work_email": j.work_email,
        "emp_code": j.emp_code,
        "manager_email": ctx["manager_email"],
    }
    if a.op == HrmsOp.CREATE_EMPLOYEE:
        data |= {
            "name": j.name,
            "personal_email": j.personal_email,
            "designation": j.designation,
            "department": j.department,
            "doj": j.doj.isoformat(),
            "work_mode": "WFO" if j.work_mode == WorkMode.WFO else "WFH",
        }
    else:
        data["due_on"] = inst.due_on.isoformat() if inst.due_on else None
    if a.op == HrmsOp.OPEN_PROBATION_REVIEW:
        data["doj"] = j.doj.isoformat()
    rc = Recipient(Channel.HRMS, Audience.STAFF, j.work_email)
    payload = {
        "op": a.op.value,
        "external_ref": f"onboarding-j{j.id}",
        "data": data,
        "task": task.code,
    }
    plan.rows.append(_row(j, inst, task, i, phase, rc, payload, env.now))


def _card(env: Env, inst, task: Task, kind, r, answers, rc: Recipient, *, is_cc: bool):
    """Buttons for Chat recipients: answers for a question, Done for a Done task."""
    if rc.channel != Channel.CHAT or is_cc or not env.settings.chat_router_url:
        return None
    common = {
        "card_id": f"ob-{task.code.lower()}-{inst.id}",
        "title": r.subject,
        "text": r.body,
        "router_url": env.settings.chat_router_url,
        "app_id": env.settings.chat_app_id,
    }
    if kind == ActionKind.QUESTION:
        return cards.question_card(inst.id, answers=answers, **common)
    if task.finish == DoneWhen.DONE:
        return cards.done_button_card(inst.id, label="Done", **common)
    return None


def _plan_calendar(env: Env, j, inst, task: Task, i, a: Action, phase, ctx, plan, reasons, text):
    if phase == "ask":
        owner = task.owner if task.owner not in NOT_MESSAGED else "pratishtha"
        key = None
        if a.shared:  # one request a day to the host, listing everyone waiting
            group = _waiting_for_time(env, task, a, j)
            ctx["joiner_list"] = "\n".join(joiner_line(x) for x in group)
            r = text("calendar_ask_group")
        else:
            r = text("calendar_ask")
        for _, rc in _resolve(env, j, [owner], reasons):
            payload = {"subject": r.subject, "body": r.body, "task": task.code, "kind": "ask"}
            if a.shared:
                key = f"grp|{task.code}|a{i}|ask|{env.today.isoformat()}|{rc.address.lower()}"
            plan.rows.append(_row(j, inst, task, i, phase, rc, payload, env.now, key=key))
        return
    start = _session_start(env, j, inst, task, a)
    if inst.session_at is None:  # default_time, or the next group session: keep it
        plan.session_at = start
        ctx["session_date"], ctx["session_time"] = f"{start:%d %b %Y}", f"{start:%H:%M}"
    group = _in_session(env, task, a, j, start) if a.shared else [j]
    ctx["joiners"] = names([x.name for x in group])
    r = text()
    attendees = []
    for role in a.attendees or _people_roles(task, a):
        for member in group:
            found = emails(env.s, member, role, env.today, env.settings)
            if not found and f"no one set up as {role}" not in reasons:
                reasons.append(f"no one set up as {role}")
            attendees += found
    attendees = sorted(dict.fromkeys(attendees))
    rc = Recipient(Channel.CALENDAR, Audience.STAFF, attendees[0] if attendees else "-")
    key = None
    if a.shared:  # one meeting; a new row only when the people in it change
        key = f"grp|{task.code}|a{i}|{phase}|{_digest(attendees)}"
    event_id = (
        f"ob{task.code[4:]}s{int(start.timestamp()):x}"
        if a.shared
        else f"ob{inst.id:x}t{task.code[4:]}"
    )
    payload = {
        "event_id": event_id,
        "summary": r.subject,
        "description": r.body,
        "start": start.isoformat(),
        "end": (start + timedelta(minutes=a.duration_minutes)).isoformat(),
        "attendees": attendees,
        "task": task.code,
    }
    plan.rows.append(_row(j, inst, task, i, phase, rc, payload, env.now, key=key))


def _plan_chat_post(env: Env, j, inst, task: Task, i, a: Action, plan, reasons, ctx, text):
    space = env.settings.space(a.space)
    if not space:
        reasons.append(f"missing CHAT_SPACE_{a.space.upper()}")
    source = next((t for t in j.tasks if t.task_code == a.from_draft), None)
    approved = _approval_for(env.s, source) if source is not None else None
    if approved is None:
        reasons.append(f"waiting for the {a.from_draft} draft to be approved")
    if not (space and approved is not None):
        return
    once = f"grp|{task.code}|a{i}|{{}}|approval{approved.id}" if a.shared else None
    rc = Recipient(Channel.CHAT, Audience.STAFF, space)
    payload = {"subject": "", "body": approved.draft["body"], "task": task.code}
    key = once.format("post") if once else None
    plan.rows.append(_row(j, inst, task, i, "post", rc, payload, env.now, key=key))
    if a.notify:  # e.g. Pratishtha: add the photo in the post's thread
        ctx["joiners"] = approved.draft.get("for") or j.name
        r = text(f"{task.code}.notify")
        for _, who in _resolve(env, j, a.notify, reasons):
            note = {"subject": r.subject, "body": r.body, "task": task.code, "kind": "notify"}
            key = (
                f"{once.format('notify')}|{who.address.lower()}"
                if once
                else f"j{j.id}|{task.code}|a{i}|notify|{who.address.lower()}"
            )
            plan.rows.append(_row(j, inst, task, i, "notify", who, note, env.now, key=key))


def _approval_for(s: Session, inst: TaskInstance) -> Approval | None:
    """The approved draft for this instance: its own, or a group draft it is part of."""
    own = _approved(s, inst)
    if own is not None:
        return own
    return s.scalar(
        select(Approval)
        .where(Approval.decision == "approve", Approval.draft.contains({"group": [inst.id]}))
        .order_by(Approval.id.desc())
    )


def _same_day(env: Env, task: Task, a: Action, i: int, j: Joiner, inst: TaskInstance):
    """A shared draft's group: j, plus everyone joining the same day whose draft is
    due and not made yet, whose depends_on tasks are done and whose details are all
    known. (joiner, instance, welcome line); j's line may be None (then j alone)."""
    claimed = set(
        env.s.scalars(
            select(JobRun.period_key).where(JobRun.period_key.like(f"act|j%|{task.code}|{i}|run"))
        )
    )
    out = []
    for x_inst, x in _group_rows(env, task.code):
        if x.doj != j.doj:
            continue
        if x.id != j.id and (
            x_inst.status in (TaskStatus.COMPLETED, TaskStatus.WAITING_FOR_APPROVAL)
            or f"act|j{x.id}|{task.code}|{i}|run" in claimed
            or open_deps(x, task.depends_on)
            or not _time_come(env, task, a, x_inst, x)
        ):
            continue
        line = welcome_line(context(env.s, x, task, x_inst, env.settings, env.messages))
        if line is None and x.id != j.id:
            continue
        out.append((x, x_inst, line))
    if any(line is None for _, _, line in out):
        return []  # j's own details are missing: the usual text says which
    return out


def _plan_chat_spaces(env: Env, j: Joiner, inst, task: Task, i, a: Action, plan, reasons):
    if not j.work_email:
        reasons.append("missing work_email")
        return
    for ref in a.spaces:
        if ref.only == AppliesTo.VTS and not j.is_vts:
            continue
        if ref.only == AppliesTo.WFO and j.work_mode != WorkMode.WFO:
            continue
        space = env.settings.space(ref.key)
        if not space:
            reasons.append(f"missing CHAT_SPACE_{ref.key.upper()}")
            continue
        rc = Recipient(Channel.CHAT_MEMBER, Audience.STAFF, space)
        payload = {"member": f"users/{j.work_email}", "space_key": ref.key, "task": task.code}
        plan.rows.append(_row(j, inst, task, i, ref.key, rc, payload, env.now))


def _plan_drive(env: Env, j: Joiner, inst, task: Task, i, a: Action, plan, reasons):
    source = next((t for t in j.tasks if t.task_code == a.source), None)
    file_id = (source.data or {}).get("report_file_id") if source is not None else None
    if not file_id:
        reasons.append(f"missing report_file_id on {a.source}")
    folder = env.settings.background_check_folder
    if not folder:
        reasons.append("missing DRIVE_BACKGROUND_CHECK_FOLDER_ID")
    if file_id and folder:
        who = j.emp_code or j.name
        rc = Recipient(Channel.DRIVE, Audience.STAFF, folder)
        payload = {
            "file_id": file_id,
            "name": f"{who} - {j.name} - Background check - {j.doj.isoformat()}",
            "task": task.code,
        }
        plan.rows.append(_row(j, inst, task, i, "save", rc, payload, env.now))


def _sheet_match(j: Joiner) -> list[str]:
    """Values that identify the joiner's existing row (update instead of a second row)."""
    return [v for v in (j.work_email, j.personal_email, j.emp_code) if v]


def _sheet_values(ctx: dict[str, Any], j: Joiner) -> dict[str, Any]:
    """The joiner's details by meaning; the Sheets client maps them to the sheet's headers."""
    return {
        "name": j.name,
        "email": j.work_email or j.personal_email,
        "personal_email": j.personal_email,
        "emp_code": j.emp_code,
        "designation": j.designation,
        "department": j.department,
        "doj": j.doj.isoformat(),
        "manager": ctx.get("manager"),
        "mentor": ctx.get("mentor"),
        "domain_owner": ctx.get("domain_owner"),
        "work_mode": "WFO" if j.work_mode == WorkMode.WFO else "WFH",
        "laptop": j.laptop_type,
        "seat": j.seat,
        "birth_date": j.birth_date.isoformat() if j.birth_date else None,
    }


# ---- running ---------------------------------------------------------------------


def _claim(s: Session, j: Joiner, st: ActionState, status: str) -> bool:
    key = f"act|j{j.id}|{st.key}"
    new = s.execute(
        insert(JobRun)
        .values(job=JOB, period_key=key, status=status)
        .on_conflict_do_nothing(index_elements=["period_key"])
        .returning(JobRun.id)
    ).scalar_one_or_none()
    return new is not None


def perform(env: Env, j: Joiner, inst: TaskInstance, task: Task, st: ActionState) -> list[int]:
    """Run one due action. Does not commit. Returns new outbox ids ([] if already run)."""
    if not _claim(env.s, j, st, "ran"):
        return []
    plan = st.plan
    ids: list[int] = []
    if plan.session_at is not None:
        inst.session_at = plan.session_at
    if plan.draft is not None:
        if not plan.group:  # a group's list of names and teams goes as it is
            _improve_draft(env, j, task, plan)
        else:
            plan.draft["written_by"] = "template"
        ids += _create_approval(env, j, inst, task, plan)
        for x, x_inst in plan.group:  # the others wait for the same approval
            _claim(env.s, x, st, "ran")
            x_inst.status = TaskStatus.WAITING_FOR_APPROVAL
            audit(
                env.s,
                ACTOR,
                "task_instance",
                x_inst.id,
                "in_group_draft",
                {"code": task.code, "with": inst.id},
            )
    for row in plan.rows:
        new = enqueue(env.s, actor=ACTOR, **row)
        if new is not None:
            ids.append(new.id)
    if plan.draft is not None:
        inst.status = TaskStatus.WAITING_FOR_APPROVAL
    elif inst.status == TaskStatus.NOT_STARTED:
        inst.status = TaskStatus.IN_PROGRESS
    audit(
        env.s,
        ACTOR,
        "task_instance",
        inst.id,
        "action_run",
        {"code": task.code, "action": st.index, "kind": st.kind, "phase": st.phase, "outbox": ids},
    )
    return ids


def _improve_draft(env: Env, j: Joiner, task: Task, plan: Plan) -> None:
    """The agent rewords the template's text (keeping every link and fact; checked by
    the agent service). The approver sees and decides on the result; without the
    agent the template's text goes as it is."""
    draft = plan.draft
    better = ask(
        env.s,
        get_agent(),
        "drafter",
        {
            "task_code": task.code,
            "task_name": task.name,
            "subject": draft["subject"],
            "body": draft["body"],
            "tone": "friendly",
            "facts": {"joiner_first": j.name.split()[0], "joining_date": j.doj.isoformat()},
        },
    )
    if better is None:
        draft["written_by"] = "template"
        return
    draft["template"] = {"subject": draft["subject"], "body": draft["body"]}
    draft["subject"], draft["body"], draft["written_by"] = (
        better["subject"],
        better["body"],
        "agent",
    )


def _create_approval(env: Env, j: Joiner, inst, task: Task, plan: Plan) -> list[int]:
    roles = plan.draft["approver_roles"]
    approver = env.s.scalar(select(Person).where(Person.roles.overlap(roles)).order_by(Person.id))
    approval = Approval(
        task_instance_id=inst.id,
        approver_id=approver.id if approver else None,
        kind="draft",
        draft=plan.draft,
    )
    env.s.add(approval)
    env.s.flush()
    who = " or ".join(r.replace("_", " ").title() for r in roles)
    about = plan.draft.get("for") or j.name
    card = (
        cards.review_card(
            approval.id,
            title=task.name,
            joiner=about,
            subject=plan.draft["subject"],
            body=plan.draft["body"],
            router_url=env.settings.chat_router_url,
            app_id=env.settings.chat_app_id,
        )
        if env.settings.chat_router_url
        else None
    )
    ids = []
    for rc, _ in plan.reviews:
        payload = {
            "subject": f"Please review: {task.name} for {about}",
            "body": (
                f"The agent has drafted '{task.name}' for {about}. {who} can approve it, "
                f"in Chat (HR Assistant) or on the dashboard (approval {approval.id}).\n\n"
                f"--- Draft ---\n{plan.draft['subject']}\n\n{plan.draft['body']}"
            ),
            "task": task.code,
            "kind": "review",
            "approval_id": approval.id,
        }
        if card and rc.channel == Channel.CHAT:
            payload["cards"] = card
        row = enqueue(
            env.s,
            key=f"j{j.id}|{task.code}|review|{approval.id}|{rc.address.lower()}",
            channel=rc.channel,
            audience=rc.audience,
            recipient=rc.address,
            payload=payload,
            send_after=env.now,
            actor=ACTOR,
            joiner_id=j.id,
            task_instance_id=inst.id,
        )
        if row is not None:
            ids.append(row.id)
    return ids


def complete(inst: TaskInstance, now: datetime, by: str) -> None:
    inst.status = TaskStatus.COMPLETED
    inst.completed_on = now.astimezone(IST).date()
    inst.completed_at = now
    inst.completed_by = by


def _fields_filled(j: Joiner, a: Action) -> bool:
    for f in a.fields:
        if f == "seat" and j.work_mode != WorkMode.WFO:
            continue  # only office joiners get a seat
        if getattr(j, f) in (None, ""):
            return False
    return True


@dataclass
class TaskRun:
    outcome: str  # ran | missed (just now) | waiting | scheduled | done (nothing left) | nothing
    outbox_ids: list[int] = field(default_factory=list)
    states: list[ActionState] = field(default_factory=list)


def run_task(env: Env, j: Joiner, inst: TaskInstance, task: Task) -> TaskRun:
    """Run what is due for one task and finish it if its done_when is met. No commit."""
    states = evaluate(env, j, inst, task)
    if not states or states[0].state == "done":
        return TaskRun("done" if states else "nothing", states=states)
    ids: list[int] = []
    missed = False
    for st in states:
        if st.state == "missed" and _claim(env.s, j, st, "missed"):
            missed = True
            audit(
                env.s,
                ACTOR,
                "task_instance",
                inst.id,
                "step_missed",
                {"code": task.code, "action": st.index, "at": st.at.isoformat()},
            )
            env.ran[st.key] = "missed"
        if st.state == "due":
            ids += perform(env, j, inst, task, st)
            env.ran[st.key] = "ran"
            st.state = "ran"
            if st.phase == "ask":  # asked for a time; the invite is still to come
                st.state, st.reasons = "waiting", ["waiting for a session time"]
    _maybe_finish(env, j, inst, task, states)
    if ids:
        return TaskRun("ran", ids, states)
    if missed:
        return TaskRun("missed", ids, states)
    worst = next((st.state for st in states if st.state in ("waiting", "scheduled")), "")
    return TaskRun(worst or "done", ids, states)  # done: nothing left to run


def _maybe_finish(env: Env, j: Joiner, inst: TaskInstance, task: Task, states) -> None:
    if inst.status == TaskStatus.COMPLETED:
        return
    finish = task.finish
    if finish == DoneWhen.SENT and states and all(st.state in ("ran", "skipped") for st in states):
        complete(inst, env.now, ACTOR)
    elif finish == DoneWhen.FIELDS:
        collect = next(a for a in task.actions if a.kind == ActionKind.COLLECT)
        if _fields_filled(j, collect):
            complete(inst, env.now, ACTOR)
            audit(env.s, ACTOR, "task_instance", inst.id, "fields_filled", {"code": task.code})


# ---- the sweep and the Cloud Tasks route ---------------------------------------------


@dataclass
class ActionSweep:
    scheduled: list[str] = field(default_factory=list)  # Cloud Task names booked
    ran: dict[str, str] = field(default_factory=dict)  # "j1 ONB-016" -> outcome
    waiting: dict[str, list[str]] = field(default_factory=dict)  # "j1 ONB-004" -> reasons
    outbox_ids: list[int] = field(default_factory=list)


def _active_joiners(s: Session, joiner_id: int | None = None) -> list[Joiner]:
    q = (
        select(Joiner)
        .options(selectinload(Joiner.tasks))
        .where(Joiner.status == JoinerStatus.ACTIVE)
        .order_by(Joiner.id)
    )
    if joiner_id is not None:
        q = q.where(Joiner.id == joiner_id)
    return list(s.scalars(q))


def sweep_actions(
    s: Session, planner: Planner, settings: Settings, queue: TaskQueue, now: datetime
) -> ActionSweep:
    """Run every due action; book Cloud Tasks for timed steps coming up. Commits."""
    out = ActionSweep()
    with_actions = {t.code: t for t in planner.catalog.active if t.actions}
    messages = get_messages()
    for j in _active_joiners(s):
        env = Env(s, planner, settings, messages, now, _claimed(s, j))
        # A task finished in the first pass (details filled in ...) frees the tasks
        # that wait for it; the second pass runs them now rather than next sweep.
        for _ in range(2):
            finished = False
            for inst in list(j.tasks):
                task = with_actions.get(inst.task_code)
                if task is None or not inst.applicable or inst.status == TaskStatus.COMPLETED:
                    continue
                at = step_at(task, inst.due_on)
                if at is not None and now < at <= now + LOOKAHEAD:
                    name = run_name(j.id, task.code, at)
                    if queue.schedule(name, run_path(j.id, task.code, at), at):
                        out.scheduled.append(name)
                    continue
                r = run_task(env, j, inst, task)
                finished |= inst.status == TaskStatus.COMPLETED
                key = f"j{j.id} {task.code}"
                if r.outcome in ("ran", "missed"):
                    out.ran[key] = r.outcome
                waiting = [x for st in r.states for x in st.reasons]
                if waiting:
                    out.waiting[key] = waiting
                else:
                    out.waiting.pop(key, None)
                out.outbox_ids += r.outbox_ids
            if not finished:
                break
        s.commit()
    return out


@dataclass(frozen=True)
class StepResult:
    outcome: str  # ran | done | early | missed | stale | waiting | inactive | disabled ...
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
    """Cloud Tasks calls this at a timed step's exact time. Commits."""
    if not settings.enabled:
        return StepResult("disabled")
    j = s.get(Joiner, joiner_id, options=[selectinload(Joiner.tasks)])
    if j is None:
        return StepResult("missing", f"joiner {joiner_id}")
    if j.status != JoinerStatus.ACTIVE:
        return StepResult("inactive", j.status.value)
    task = next((t for t in planner.catalog.active if t.code == code.upper()), None)
    if task is None or task.timing.time is None or not task.actions:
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
    env = Env(s, planner, settings, get_messages(), now, _claimed(s, j))
    r = run_task(env, j, inst, task)
    s.commit()
    if r.outcome == "ran":
        return StepResult("ran", inst.status.value, tuple(r.outbox_ids))
    if r.outcome == "missed":
        return StepResult("missed", f"more than {LATE_LIMIT} after {at.isoformat()}")
    if r.outcome == "waiting":
        reasons = [x for st in r.states for x in st.reasons]
        return StepResult("waiting", "; ".join(reasons))
    return StepResult("done", "already run")


def status_of(
    s: Session, planner: Planner, settings: Settings, joiner: Joiner, now: datetime
) -> list[dict[str, Any]]:
    """What each of the joiner's actions is doing, for HR (read-only)."""
    env = Env(s, planner, settings, get_messages(), now, _claimed(s, joiner))
    tasks = {t.code: t for t in planner.catalog.active if t.actions}
    out = []
    for inst in joiner.tasks:
        task = tasks.get(inst.task_code)
        if task is None:
            continue
        for st in evaluate(env, joiner, inst, task):
            out.append(
                {
                    "code": st.code,
                    "action": st.index,
                    "kind": st.kind,
                    "state": st.state,
                    "at": st.at,
                    "reasons": st.reasons,
                    "done_when": task.finish.value if task.finish else None,
                }
            )
    return out
