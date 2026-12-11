"""Schedule preview: run the engine for a joiner profile typed into the URL.

Shows what the engine would plan for a joiner profile without saving it, so HR
and developers can compare it with the tracker spreadsheet.
"""

from __future__ import annotations

from datetime import date
from html import escape

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import HTMLResponse

from .catalog import get_catalog
from .engine import Health, JoinerProfile, WorkMode, assess_joiner, load_calendar, summarize
from .ui import badge, icon, layout, role_label, rule, stat_card

router = APIRouter()

# Defaults = the example joiner in Task Tracker v2.
EXAMPLE = {
    "offer": date(2026, 12, 7),
    "doj": date(2027, 1, 4),
    "today": date(2026, 12, 10),
}

# (label, badge tone, dot)
HEALTH_LABEL = {
    Health.OVERDUE: ("Overdue", "red", True),
    Health.DUE_TODAY: ("Due today", "amber", True),
    Health.DUE_SOON: ("Due soon", "amber", False),
    Health.UPCOMING: ("Upcoming", "blue", False),
    Health.DONE_ON_TIME: ("Done on time", "green", True),
    Health.DONE_LATE: ("Done late", "amber", True),
    Health.NO_FIXED_DATE: ("No fixed date", "grey", False),
    Health.NOT_APPLICABLE: ("Not applicable", "grey", True),
    Health.TO_BE_CONFIRMED: ("To be confirmed", "amber", False),
}
STEP_LABEL = {
    "none": "",
    "remind_owner": "Remind owner",
    "remind_again_inform_pratishtha": "Remind again + inform Pratishtha",
    "inform_pratishtha_and_shweta": "Inform Pratishtha + Shweta",
}


def _profile(offer, doj, work_mode, vts, fresher, senior, finance_hr) -> JoinerProfile:
    try:
        return JoinerProfile(
            offer_accepted_on=offer,
            doj=doj,
            work_mode=work_mode,
            is_vts=vts,
            is_fresher=fresher,
            is_senior={"yes": True, "no": False}.get(senior),
            is_finance_hr=finance_hr,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.get("/api/preview")
def preview_json(
    offer: date = EXAMPLE["offer"],
    doj: date = EXAMPLE["doj"],
    today: date = EXAMPLE["today"],
    work_mode: WorkMode = WorkMode.WFO,
    vts: bool = False,
    fresher: bool = True,
    senior: str = Query(default="no", pattern="^(yes|no|unknown)$"),
    finance_hr: bool = False,
) -> dict:
    p = _profile(offer, doj, work_mode, vts, fresher, senior, finance_hr)
    rows = assess_joiner(get_catalog(), p, today, load_calendar())
    s = summarize(rows)
    return {
        "summary": s.__dict__ | {"overdue_by_owner": dict(s.overdue_by_owner)},
        "tasks": [r.__dict__ for r in rows],
    }


@router.get("/preview", response_class=HTMLResponse)
def preview_page(
    offer: date = EXAMPLE["offer"],
    doj: date = EXAMPLE["doj"],
    today: date = EXAMPLE["today"],
    work_mode: WorkMode = WorkMode.WFO,
    vts: bool = False,
    fresher: bool = True,
    senior: str = Query(default="no", pattern="^(yes|no|unknown)$"),
    finance_hr: bool = False,
    hide_na: bool = False,
) -> str:
    cat = get_catalog()
    cal = load_calendar()
    p = _profile(offer, doj, work_mode, vts, fresher, senior, finance_hr)
    rows = assess_joiner(cat, p, today, cal)
    s = summarize(rows)
    e = escape

    trs = []
    for a in rows:
        if hide_na and a.health in (Health.NOT_APPLICABLE, Health.TO_BE_CONFIRMED):
            continue
        t = cat.get(a.code)
        label, tone, dot = HEALTH_LABEL[a.health]
        due = (
            f"{a.due_on:%a}, <b>{a.due_on.day} {a.due_on:%b %Y}</b>"
            if a.due_on
            else '<span class="m">-</span>'
        )
        late = "" if a.working_days_late in (None, 0) else str(a.working_days_late)
        step = STEP_LABEL[a.escalation]
        trs.append(
            f"<tr{' class=dim' if not a.applicable else ''}><td class=code>{e(a.code)}</td>"
            f"<td>{e(t.name)}</td>"
            f"<td>{e(role_label(a.owner))}</td>"
            f"<td style='white-space:nowrap'>{due}</td>"
            f"<td>{badge(label, tone, dot)}</td>"
            f"<td class=num>{late}</td>"
            f"<td>{badge(step, 'red' if 'Shweta' in step else 'amber') if step else ''}</td>"
            f"<td class=code>{e(', '.join(a.blocked_by))}</td></tr>"
        )
    table = (
        '<div class="table"><div class="scroll"><table style="min-width:1050px"><thead><tr>'
        "<th>ID</th><th>Task</th><th>Owner</th><th>Due date</th><th>Health</th>"
        "<th style='text-align:right'>Working days late</th><th>Escalation step now</th>"
        f"<th>Waiting on</th></tr></thead><tbody>{''.join(trs)}</tbody></table></div></div>"
        if trs
        else '<div class="table"><div class="empty">No tasks to show.</div></div>'
    )

    def field(label: str, control: str) -> str:
        return f'<label class="field">{label}{control}</label>'

    def sel(label: str, name: str, value: str, options: list[tuple[str, str]]) -> str:
        opts = "".join(
            f'<option value="{v}"{" selected" if v == value else ""}>{lab}</option>'
            for v, lab in options
        )
        return field(label, f'<select name="{name}">{opts}</select>')

    yn = [("true", "Yes"), ("false", "No")]
    form = f"""<form class="card form" method="get">
{field("Offer accepted", f'<input type="date" name="offer" value="{offer}">')}
{field("Date of joining", f'<input type="date" name="doj" value="{doj}">')}
{field("Status as of", f'<input type="date" name="today" value="{today}">')}
{sel("Work mode", "work_mode", work_mode, [("wfo", "WFO (office)"), ("wfh", "WFH")])}
{sel("VTS", "vts", str(vts).lower(), yn)}
{sel("Fresher", "fresher", str(fresher).lower(), yn)}
{sel("Senior", "senior", senior, [("no", "No"), ("yes", "Yes"), ("unknown", "Not decided")])}
{sel("Finance / HR", "finance_hr", str(finance_hr).lower(), yn)}
{sel("Show", "hide_na", str(hide_na).lower(), [("false", "All tasks"), ("true", "Only applicable")])}
<button class="btn" type="submit">Run</button></form>"""

    owners = ", ".join(f"{e(role_label(k))} {v}" for k, v in s.overdue_by_owner.items())
    pct = "-" if s.on_time_to_day_one_pct is None else f"{s.on_time_to_day_one_pct}%"
    hero = stat_card(
        "Tasks that apply",
        s.applicable,
        f"{s.completion_pct}% complete · joining {doj.day} {doj:%b %Y}",
        hero=True,
    )
    cards = (
        f'<div class="cards two">{hero}'
        + stat_card(
            "Overdue",
            s.overdue,
            owners or "Nothing overdue",
            tone="red" if s.overdue else "blue",
        )
        + "</div>"
        + '<div class="cards" style="margin-top:20px">'
        + stat_card("Due today", s.due_today)
        + stat_card("Due in 3 days", s.due_soon)
        + stat_card("On time to day one", pct, "Target 95%")
        + stat_card("Holidays loaded", len(cal.holidays), "config/holidays.yaml")
        + "</div>"
    )
    return layout(
        "Schedule Preview",
        "preview",
        f"{form}{rule('Status')}{cards}{rule('Tasks')}{table}",
        subtitle="What the engine plans for one joiner, as of the chosen date. Nothing is "
        "saved or sent. Defaults are the tracker's example joiner.",
        actions=f'<a class="btn ghost" href="/">Task Catalog {icon("arrow")}</a>',
        band=True,
    )
