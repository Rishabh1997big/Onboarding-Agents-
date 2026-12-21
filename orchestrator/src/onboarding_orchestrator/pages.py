"""HR pages: joiners, one joiner, approvals (signed-in staff, as the API).

Server-rendered in the HRMS style (ui.py). The pages only show; every change goes
through the JSON API from the page's buttons (ui.ACTIONS_JS), so the same HR and
approver checks and the audit log apply. Buttons that change things are shown to HR;
approval buttons to everyone (the API says no to someone who is not the approver).
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from html import escape
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .catalog import Task
from .catalog.schema import ActionKind
from .db import Approval, Joiner, JoinerStatus, Person, TaskInstance, get_session
from .engine import Health, TaskStatus
from .joiners import service
from .joiners.api import get_planner
from .joiners.service import NotFound, Planner
from .messaging.actions import status_of
from .messaging.dispatcher import get_now
from .messaging.reminders import catch_up_steps
from .people.roles import JOINER_PEOPLE
from .preview import HEALTH_LABEL
from .security.dashboard import Viewer, get_viewer
from .settings import Settings, get_settings
from .ui import ACTIONS_JS, badge, icon, layout, role_label, rule, stat_card

router = APIRouter(include_in_schema=False)
IST = ZoneInfo("Asia/Kolkata")
e = escape

STATUS_LABEL = {
    TaskStatus.NOT_STARTED: ("Not started", "grey"),
    TaskStatus.IN_PROGRESS: ("In progress", "blue"),
    TaskStatus.WAITING_FOR_APPROVAL: ("Waiting for approval", "amber"),
    TaskStatus.BLOCKED: ("Blocked", "red"),
    TaskStatus.COMPLETED: ("Done", "green"),
}
JOINER_STATUS = {
    JoinerStatus.ACTIVE: ("Active", "blue"),
    JoinerStatus.COMPLETED: ("Completed", "green"),
    JoinerStatus.WITHDRAWN: ("Withdrawn", "grey"),
}
# What the agent is doing for a task, most important first: (state, label, tone).
AGENT_STATE = [
    ("missed", "Missed", "red"),
    ("waiting", "Waiting", "amber"),
    ("due", "Sending now", "blue"),
    ("scheduled", "Scheduled", "blue"),
    ("ran", "Sent", "green"),
    ("done", "Done", "green"),
    ("earlier", "Left to HR", "grey"),
]
PEOPLE_LABEL = {
    "manager_id": "Manager",
    "mentor_id": "Mentor",
    "domain_owner_id": "Domain owner",
    "recruiter_id": "Recruiter",
    "hr_buddy_id": "HR buddy",
    "work_buddy_id": "Work buddy",
}


def _page(title: str, active: str, body: str, viewer: Viewer, **kw: Any) -> str:
    who = f"{viewer.name} · {'HR' if viewer.is_hr else 'Staff'}"
    return layout(
        title, active, '<div id="msg" hidden></div>' + body, who=who, scripts=ACTIONS_JS, **kw
    )


def _day(d: date | None) -> str:
    return f"{d:%a}, <b>{d.day} {d:%b %Y}</b>" if d else '<span class="m">-</span>'


def _when(t: datetime | None) -> str:
    if t is None:
        return ""
    t = t.astimezone(IST)
    return f"{t.day} {t:%b}, {t:%H:%M}"


def _attr(value: Any) -> str:
    return e(json.dumps(value) if not isinstance(value, str) else value, quote=True)


def _button(
    label: str,
    url: str,
    *,
    method: str = "POST",
    body: Any = None,
    tone: str = "",
    confirm: str = "",
    done: str = "",
    extra: str = "",
) -> str:
    attrs = f' data-call="{_attr(url)}" data-method="{method}"'
    if body is not None:
        attrs += f' data-body="{_attr(body)}"'
    if confirm:
        attrs += f' data-confirm="{_attr(confirm)}"'
    if done:
        attrs += f' data-done="{_attr(done)}"'
    return f'<button type="button" class="btn sm {tone}"{attrs}{extra}>{e(label)}</button>'


def _progress(done: int, total: int) -> str:
    pct = round(100 * done / total) if total else 0
    return (
        f'<div class="bar" role="img" aria-label="{pct}% done"><i style="width:{pct}%"></i></div>'
        f'<span class="m">{done} of {total} done</span>'
    )


def _table(head: list[str], rows: list[str], min_width: int, empty: str) -> str:
    if not rows:
        return f'<div class="table"><div class="empty">{e(empty)}</div></div>'
    th = "".join(f"<th>{h}</th>" for h in head)
    return (
        f'<div class="table"><div class="scroll"><table style="min-width:{min_width}px">'
        f"<thead><tr>{th}</tr></thead><tbody>{''.join(rows)}</tbody></table></div></div>"
    )


# ---- joiners ---------------------------------------------------------------------


@router.get("/joiners", response_class=HTMLResponse)
def joiners_page(
    status: str = Query(default="active", pattern="^(active|completed|withdrawn|all)$"),
    s: Session = Depends(get_session),
    planner: Planner = Depends(get_planner),
    viewer: Viewer = Depends(get_viewer),
) -> str:
    today = service.today_ist()
    everyone = service.list_joiners(s)
    shown = [j for j in everyone if status == "all" or j.status.value == status]
    active = [j for j in everyone if j.status == JoinerStatus.ACTIVE]
    overdue = 0
    rows = []
    for j in shown:
        _, summ = service.assess(j, planner, today)
        if j.status == JoinerStatus.ACTIVE:
            overdue += summ.overdue
        label, tone = JOINER_STATUS[j.status]
        late = (
            badge(f"{summ.overdue} overdue", "red", dot=True)
            if summ.overdue
            else badge("On track", "green", dot=True)
        )
        role = " · ".join(e(x) for x in (j.designation, j.department) if x)
        rows.append(
            f'<tr><td><a href="/joiners/{j.id}"><b>{e(j.name)}</b></a>'
            f'<br><span class="m">{role or e(j.personal_email)}</span></td>'
            f"<td style='white-space:nowrap'>{_day(j.doj)}</td>"
            f"<td>{e(j.work_mode.value.upper())}</td>"
            f"<td>{_progress(summ.completed, summ.applicable)}</td>"
            f"<td>{late if j.status == JoinerStatus.ACTIVE else ''}</td>"
            f"<td>{badge(label, tone)}</td></tr>"
        )
    soon = [j for j in active if today <= j.doj <= today + timedelta(days=7)]
    waiting = len(_pending(s))
    cards = (
        '<div class="cards">'
        + stat_card("Active joiners", len(active), "Onboarding in progress", hero=True)
        + stat_card("Joining in 7 days", len(soon), ", ".join(j.name for j in soon[:3]) or "-")
        + stat_card(
            "Overdue tasks", overdue, "Across active joiners", tone="red" if overdue else "blue"
        )
        + stat_card(
            "Approvals waiting", waiting, "Drafts to approve", tone="amber" if waiting else ""
        )
        + "</div>"
    )
    counts = {
        k: sum(1 for j in everyone if j.status.value == k)
        for k in ("active", "completed", "withdrawn")
    }
    counts["all"] = len(everyone)
    tabs = "".join(
        f'<a href="?status={k}" class="{"on" if k == status else ""}">{k.capitalize()}'
        f'<span class="count">{counts[k]}</span></a>'
        for k in ("active", "completed", "withdrawn", "all")
    )
    table = _table(
        ["Joiner", "Joining", "Mode", "Progress", "Health", "Status"],
        rows,
        900,
        "No joiners here yet." + (" Add one with the button above." if viewer.is_hr else ""),
    )
    add = (
        f'<a class="btn" href="/joiners/new">{icon("plus")} Add joiner</a>' if viewer.is_hr else ""
    )
    return _page(
        "Joiners",
        "joiners",
        f'{cards}<div class="tabs" style="margin-top:32px">{tabs}</div>{table}',
        viewer,
        subtitle=f"Everyone in onboarding, by joining date · as of {today.day} {today:%b %Y}",
        actions=add,
    )


@router.get("/joiners/new", response_class=HTMLResponse)
def new_joiner_page(s: Session = Depends(get_session), viewer: Viewer = Depends(get_viewer)) -> str:
    if not viewer.is_hr:
        raise HTTPException(403, "only HR can add joiners")
    people = list(s.scalars(select(Person).order_by(Person.name)))

    def field(label: str, control: str, cls: str = "") -> str:
        return f'<label class="field {cls}">{label}{control}</label>'

    def text(label: str, name: str, kind: str = "text", required: bool = False) -> str:
        req = " required" if required else ""
        return field(label, f'<input type="{kind}" name="{name}"{req}>')

    def yes_no(label: str, name: str, default: bool = False) -> str:
        opts = "".join(
            f'<option value="{v}"{" selected" if (v == "true") == default else ""}>{lab}</option>'
            for v, lab in (("true", "Yes"), ("false", "No"))
        )
        return field(label, f'<select name="{name}" data-type="bool">{opts}</select>')

    def person(col: str) -> str:
        opts = '<option value="">Not assigned yet</option>' + "".join(
            f'<option value="{p.id}">{e(p.name)}</option>' for p in people
        )
        return field(PEOPLE_LABEL[col], f'<select name="{col}" data-type="int">{opts}</select>')

    senior = (
        '<select name="is_senior" data-type="bool"><option value="">Not decided</option>'
        '<option value="true">Yes</option><option value="false">No</option></select>'
    )
    form = f"""<form class="card form" data-call="/api/joiners" data-method="POST"
 data-next="/joiners/{{id}}" data-done="Joiner added: the agent has planned their tasks">
{text("Full name", "name", required=True)}
{text("Personal email", "personal_email", "email", required=True)}
{text("Designation", "designation")}
{text("Department", "department")}
{text("Offer accepted on", "offer_accepted_on", "date", required=True)}
{text("Date of joining", "doj", "date", required=True)}
{
        field(
            "Work mode",
            '<select name="work_mode"><option value="wfo">WFO (office)</option>'
            '<option value="wfh">WFH</option></select>',
        )
    }
{yes_no("Fresher", "is_fresher")}
{field("Senior", senior)}
{yes_no("VTS", "is_vts")}
{yes_no("Finance / HR", "is_finance_hr")}
<div class="full">{rule("Who looks after them")}</div>
{"".join(person(c) for c in JOINER_PEOPLE.values())}
<div class="full m">{"No staff added yet: assign people later." if not people else ""}</div>
<div class="full"><button class="btn" type="submit">{icon("plus")} Add joiner</button></div>
</form>"""
    return _page(
        "Add joiner",
        "joiners",
        form,
        viewer,
        subtitle="The agent plans all 62 tasks from these details. More details (laptop, seat, "
        "address) can be added later.",
        actions=f'<a class="btn ghost" href="/joiners">{icon("back")} Joiners</a>',
        band=True,
    )


@router.get("/joiners/{joiner_id}", response_class=HTMLResponse)
def joiner_page(
    joiner_id: int,
    all_tasks: bool = False,
    s: Session = Depends(get_session),
    planner: Planner = Depends(get_planner),
    settings: Settings = Depends(get_settings),
    now: datetime = Depends(get_now),
    viewer: Viewer = Depends(get_viewer),
) -> str:
    try:
        j = service.get_joiner(s, joiner_id)
    except NotFound as ex:
        raise HTTPException(404, str(ex)) from ex
    today = service.today_ist()
    rows, summ = service.assess(j, planner, today)
    agent: dict[str, list] = {}
    for st in status_of(s, planner, settings, j, now):
        agent.setdefault(st["code"], []).append(st)
    insts = {t.task_code: t for t in j.tasks}
    api = f"/api/joiners/{j.id}"
    hr = viewer.is_hr and j.status == JoinerStatus.ACTIVE

    trs = []
    for a in rows:
        if not all_tasks and a.health in (Health.NOT_APPLICABLE, Health.TO_BE_CONFIRMED):
            continue
        task = planner.catalog.get(a.code)
        inst = insts.get(a.code)
        h_label, h_tone, h_dot = HEALTH_LABEL[a.health]
        s_label, s_tone = STATUS_LABEL[a.status]
        done_by = (
            f'<br><span class="m">{e(inst.completed_by or "")}</span>'
            if inst and a.status == TaskStatus.COMPLETED and inst.completed_by
            else ""
        )
        trs.append(
            f"<tr{' class=dim' if not a.applicable else ''}><td class=code>{e(a.code)}</td>"
            f"<td><b>{e(task.name)}</b><br><span class='m'>{e(role_label(a.owner))}</span></td>"
            f"<td style='white-space:nowrap'>{_day(a.due_on)}</td>"
            f"<td>{badge(h_label, h_tone, h_dot)}</td>"
            f"<td>{badge(s_label, s_tone)}{done_by}</td>"
            f"<td>{_agent_cell(agent.get(a.code, []))}</td>"
            f"<td>{_task_actions(api, task, inst, a.applicable) if hr and inst else ''}</td></tr>"
        )
    table = _table(
        ["ID", "Task and owner", "Due", "Health", "Status", "Agent", "Actions" if hr else ""],
        trs,
        1200,
        "No tasks to show.",
    )

    label, tone = JOINER_STATUS[j.status]
    people_ids = {col: getattr(j, col) for col in JOINER_PEOPLE.values()}
    names = {
        p.id: p.name
        for p in s.scalars(
            select(Person).where(Person.id.in_([i for i in people_ids.values() if i]))
        )
    }
    facts = [
        ("Designation", j.designation),
        ("Department", j.department),
        ("Joining", f"{j.doj:%a}, {j.doj.day} {j.doj:%b %Y}"),
        ("Offer accepted", f"{j.offer_accepted_on.day} {j.offer_accepted_on:%b %Y}"),
        (
            "Agent started",
            f"{j.tracked_from.day} {j.tracked_from:%b %Y}" if j.tracked_from else "Whole plan",
        ),
        ("Work mode", j.work_mode.value.upper()),
        ("Personal email", j.personal_email),
        ("Work email", j.work_email),
        (
            "Fresher / Senior / VTS",
            " / ".join(_yn(v) for v in (j.is_fresher, j.is_senior, j.is_vts)),
        ),
    ] + [(PEOPLE_LABEL[c], names.get(i) if i else None) for c, i in people_ids.items()]
    dl = "".join(
        f"<div><dt>{e(k)}</dt><dd>{e(str(v)) if v not in (None, '') else '<span class=m>-</span>'}"
        f"</dd></div>"
        for k, v in facts
    )
    details = f'<div class="card"><dl class="facts">{dl}</dl></div>'
    owners = ", ".join(f"{e(role_label(k))} {v}" for k, v in summ.overdue_by_owner.items())
    cards = (
        '<div class="cards">'
        + stat_card(
            "Tasks that apply", summ.applicable, f"{summ.completion_pct}% complete", hero=True
        )
        + stat_card("Done", summ.completed, tone="blue")
        + stat_card(
            "Overdue",
            summ.overdue,
            owners or "Nothing overdue",
            tone="red" if summ.overdue else "blue",
        )
        + stat_card("Due today", summ.due_today, f"{summ.due_soon} more in 3 days")
        + "</div>"
    )
    bgc = _background_check(api, insts.get(service.BACKGROUND_CHECK), hr)
    earlier = _earlier(api, j, planner, hr)
    drafts = _pending(s, joiner_id=j.id)
    waiting = (
        f'<div class="card">{badge(f"{len(drafts)} draft(s) waiting for approval", "amber", True)}'
        f' <a href="/approvals">Open Approvals {icon("arrow")}</a></div>'
        if drafts
        else ""
    )
    toggle = (
        f'<a class="btn ghost" href="?all_tasks={str(not all_tasks).lower()}">'
        f"{'Only tasks that apply' if all_tasks else 'Show all 62 tasks'}</a>"
    )
    acts = f'<a class="btn ghost" href="/joiners">{icon("back")} Joiners</a>'
    if hr:
        acts += _button(
            "Mark withdrawn",
            api,
            method="PATCH",
            body={"status": "withdrawn"},
            tone="red",
            confirm=f"Stop onboarding for {j.name}? The agent sends nothing more for them.",
            done="Marked withdrawn: the agent has stopped",
        )
    body = (
        f"{details}{rule('Status')}{cards}"
        f'<div class="stack" style="margin-top:20px">{earlier}{bgc}{waiting}</div>'
        f'<div class="head-row" style="margin-top:34px"><div class="grow">'
        f'<div class="rule label" style="margin:0">Tasks</div></div>{toggle}</div>'
        f'<div style="margin-top:16px">{table}</div>'
    )
    return _page(
        j.name,
        "joiners",
        body,
        viewer,
        subtitle=f"{badge(label, tone)} as of {today.day} {today:%b %Y}",
        actions=acts,
        band=True,
    )


def _earlier(api: str, j: Joiner, planner: Planner, hr: bool) -> str:
    """A joiner added late: the open steps from before the agent took them on."""
    steps = catch_up_steps(j, {t.code: t for t in planner.catalog.active})
    if not steps:
        return ""
    n = len(steps)
    text = (
        f"{n} step{'s were' if n != 1 else ' was'} due before the agent started on "
        f"{j.tracked_from.day} {j.tracked_from:%b %Y}. The agent does not do or chase "
        f"{'them' if n != 1 else 'it'}: mark each one done below once it is settled."
    )
    button = (
        " "
        + _button(
            "Let the agent do them too",
            api,
            method="PATCH",
            body={"tracked_from": None},
            tone="ghost",
            confirm=(
                f"The agent will do and chase all {n} older step(s) for {j.name}, "
                "and send the late reminders for them. Go ahead?"
            ),
            done="The agent now covers the whole plan",
        )
        if hr
        else ""
    )
    return (
        f'<div class="card">{badge("Added late", "amber", True)} '
        f"<span>{e(text)}</span>{button}</div>"
    )


def _yn(v: bool | None) -> str:
    return "?" if v is None else ("Yes" if v else "No")


def _agent_cell(states: list[dict]) -> str:
    if not states:
        return '<span class="m">-</span>'
    have = {st["state"] for st in states}
    for state, label, tone in AGENT_STATE:
        if state not in have:
            continue
        st = next(x for x in states if x["state"] == state)
        note = ""
        if state in ("scheduled", "due") and st["at"]:
            note = _when(st["at"])
        elif state in ("waiting", "missed") and st["reasons"]:
            note = st["reasons"][0]
        elif state == "earlier":
            note = "Due before the agent started"
        extra = f'<br><span class="m">{e(note)}</span>' if note else ""
        return f"{badge(label, tone)}{extra}"
    return '<span class="m">-</span>'


def _task_actions(api: str, task: Task, inst: TaskInstance, applicable: bool) -> str:
    if not applicable:
        return ""
    url = f"{api}/tasks/{task.code}"
    out = []
    if inst.status == TaskStatus.COMPLETED:
        out.append(
            _button(
                "Undo",
                url,
                method="PUT",
                body={"status": "not_started"},
                tone="ghost",
                done=f"{task.code} reopened",
            )
        )
    else:
        out.append(
            _button(
                "Mark done",
                url,
                method="PUT",
                body={"status": "completed"},
                tone="green",
                done=f"{task.code} marked done",
            )
        )
    if task.outcomes:
        sid = f"o-{task.code}"
        opts = "".join(
            f'<option value="{e(o)}"{" selected" if o == inst.outcome else ""}>'
            f"{e(o.replace('_', ' ').capitalize())}</option>"
            for o in task.outcomes
        )
        out.append(
            f'<select id="{sid}" aria-label="Answer for {task.code}">'
            f'<option value="" disabled{"" if inst.outcome else " selected"}>Answer…</option>'
            f"{opts}</select>"
            + _button(
                "Save answer",
                f"{url}/outcome",
                method="PUT",
                tone="ghost",
                done=f"{task.code} answer saved",
                extra=f' data-from="{sid}" data-key="outcome"',
            )
        )
    if any(a.kind == ActionKind.CALENDAR for a in task.actions):
        sid = f"t-{task.code}"
        value = (
            inst.session_at.astimezone(IST).strftime("%Y-%m-%dT%H:%M") if inst.session_at else ""
        )
        out.append(
            f'<input type="datetime-local" id="{sid}" value="{value}" '
            f'aria-label="Session time for {task.code}">'
            + _button(
                "Set time",
                f"{url}/session",
                method="PUT",
                tone="ghost",
                done=f"{task.code} session time saved",
                extra=f' data-from="{sid}" data-key="starts_at" data-kind="datetime"',
            )
        )
    return f'<div class="row-acts">{"".join(out)}</div>'


def _background_check(api: str, inst: TaskInstance | None, hr: bool) -> str:
    """ONB-003: the report HR enters until Ongrid is connected, then Shweta or
    Niranjan's decision."""
    if inst is None or not inst.applicable:
        return ""
    data = inst.data or {}
    head = '<div class="label">Background check (ONB-003)</div>'
    if inst.status == TaskStatus.COMPLETED:
        result = (inst.outcome or "done").replace("_", " ").capitalize()
        return f'<div class="card">{head}<p>{badge(result, "green", True)}</p></div>'
    if data.get("report_summary"):
        concern = (
            badge("Concern found: Shweta and Niranjan alerted", "red", True)
            if data.get("concerns")
            else badge("No concern", "green", True)
        )
        return (
            f'<div class="card">{head}<p>{concern} '
            f"{badge('Waiting for Shweta or Niranjan to decide', 'amber')}</p>"
            f'<div class="draft">{e(data["report_summary"])}</div></div>'
        )
    if not hr:
        return f'<div class="card">{head}<p class="m">Report not in yet.</p></div>'
    return f"""<form class="card form" data-call="{api}/background-check" data-method="POST"
 data-done="Report saved: Shweta and Niranjan will be asked to decide">
<div class="full">{head}<div class="note">When Ongrid's report comes, put it in Drive and enter it
here. Shweta and Niranjan then get Approve / Hold / Reject.</div></div>
<label class="field">Drive file id of the report<input name="report_file_id" required
 pattern="[A-Za-z0-9_-]{{10,200}}" placeholder="1AbC..."></label>
<label class="field full">Summary
<textarea name="summary" required maxlength="2000"></textarea></label>
<label class="field check"><input type="checkbox" name="concerns"> There is a concern (alerts
 Shweta and Niranjan at once)</label>
<div class="full"><button class="btn" type="submit">Save report</button></div></form>"""


# ---- approvals -------------------------------------------------------------------


def _pending(s: Session, joiner_id: int | None = None) -> list[tuple[Approval, TaskInstance]]:
    q = (
        select(Approval, TaskInstance)
        .join(TaskInstance, Approval.task_instance_id == TaskInstance.id)
        .where((Approval.decision.is_(None)) | (Approval.decision == "hold"))
        .order_by(Approval.created_at, Approval.id)
    )
    if joiner_id is not None:
        q = q.where(TaskInstance.joiner_id == joiner_id)
    return [(a, i) for a, i in s.execute(q).all()]


@router.get("/approvals", response_class=HTMLResponse)
def approvals_page(
    s: Session = Depends(get_session),
    planner: Planner = Depends(get_planner),
    viewer: Viewer = Depends(get_viewer),
) -> str:
    items = []
    for a, inst in _pending(s):
        j = s.get(Joiner, inst.joiner_id)
        task = planner.catalog.get(inst.task_code)
        draft = a.draft or {}
        about = draft.get("for") or j.name
        state = (
            badge("On hold", "amber", True)
            if a.decision == "hold"
            else badge("Waiting", "blue", True)
        )
        who = " or ".join(role_label(r) for r in draft.get("approver_roles") or task.approver)
        goes = ", ".join(sorted({role_label(t["role"]) for t in draft.get("to") or []}))
        url = f"/api/approvals/{a.id}/decision"
        buttons = "".join(
            _button(lab, url, body={"decision": d}, tone=tone, done=msg, confirm=conf)
            for lab, d, tone, msg, conf in (
                ("Approve", "approve", "green", "Approved: the agent sends it", ""),
                ("Hold", "hold", "ghost", "On hold", ""),
                (
                    "Reject",
                    "reject",
                    "red",
                    "Rejected: the task goes back to a person",
                    "Reject this draft? Nothing is sent; someone does it by hand.",
                ),
            )
            if not (d == "hold" and a.decision == "hold")
        )
        group = (
            badge(f"One post for {len(draft['group'])} joiners", "cyan")
            if draft.get("group")
            else ""
        )
        items.append(
            f'<div class="card"><div class="head-row"><div class="grow">'
            f'<div class="label">{e(task.code)} · approval {a.id}</div>'
            f'<div style="font-size:20px;font-weight:600;margin-top:6px">{e(task.name)}</div>'
            f'<div class="note">For <a href="/joiners/{j.id}">{e(about)}</a> · '
            f"{e(who)} decides{' · goes to ' + e(goes) if goes else ''}"
            f" · drafted {_when(a.created_at)}</div></div>{state}{group}</div>"
            f'<div class="draft"><b>{e(draft.get("subject") or "")}</b>\n\n'
            f"{e(draft.get('body') or '')}</div>"
            f'<div class="row-acts">{buttons}</div></div>'
        )
    body = (
        f'<div class="stack">{"".join(items)}</div>'
        if items
        else '<div class="table"><div class="empty">Nothing waiting for approval.</div></div>'
    )
    return _page(
        "Approvals",
        "approvals",
        body,
        viewer,
        subtitle="Drafts the agent wrote, waiting for a yes before anything is sent. The same "
        "buttons are on the Chat card.",
        band=True,
    )
