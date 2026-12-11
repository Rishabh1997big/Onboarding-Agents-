"""Schedule preview: run the engine for a joiner profile typed into the URL.

No database yet: this shows what the engine would plan for a joiner, so HR
and developers can compare it with the tracker spreadsheet.
"""

from __future__ import annotations

from datetime import date
from html import escape

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import HTMLResponse

from .catalog import get_catalog
from .engine import Health, JoinerProfile, WorkMode, assess_joiner, load_calendar, summarize

router = APIRouter()

# Defaults = the example joiner in Task Tracker v2.
EXAMPLE = {
    "offer": date(2026, 12, 7),
    "doj": date(2027, 1, 4),
    "today": date(2026, 12, 10),
}

HEALTH_LABEL = {
    Health.OVERDUE: ("Overdue", "#c1121f", "#fbeaeb"),
    Health.DUE_TODAY: ("Due today", "#9a5b00", "#fff1d6"),
    Health.DUE_SOON: ("Due soon", "#9a5b00", "#fff7e0"),
    Health.UPCOMING: ("Upcoming", "#10131a", "transparent"),
    Health.DONE_ON_TIME: ("Done on time", "#1d6b2f", "#eef6ee"),
    Health.DONE_LATE: ("Done late", "#9a5b00", "#fff7e0"),
    Health.NO_FIXED_DATE: ("No fixed date", "#5a6070", "transparent"),
    Health.NOT_APPLICABLE: ("Not applicable", "#9aa1b0", "transparent"),
    Health.TO_BE_CONFIRMED: ("To be confirmed", "#9a5b00", "#fff7e0"),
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
        label, fg, bg = HEALTH_LABEL[a.health]
        due = a.due_on.strftime("%d-%b-%Y (%a)") if a.due_on else ""
        late = "" if a.working_days_late in (None, 0) else str(a.working_days_late)
        dim = ' style="color:#9aa1b0"' if not a.applicable else ""
        trs.append(
            f"<tr{dim}><td class=c>{e(a.code)}</td><td>{e(t.name)}</td>"
            f"<td>{e(a.owner.replace('_', ' ').capitalize())}</td>"
            f"<td class=c>{e(due)}</td>"
            f'<td><span class=h style="color:{fg};background:{bg}">{e(label)}</span></td>'
            f"<td class=n>{late}</td><td>{e(STEP_LABEL[a.escalation])}</td>"
            f"<td class=c>{e(', '.join(a.blocked_by))}</td></tr>"
        )

    def sel(name: str, value: str, options: list[tuple[str, str]]) -> str:
        opts = "".join(
            f'<option value="{v}"{" selected" if v == value else ""}>{lab}</option>'
            for v, lab in options
        )
        return (
            f'<label>{name}<select name="{name.lower().replace(" ", "_")}">{opts}</select></label>'
        )

    yn = [("true", "Yes"), ("false", "No")]
    owners = ", ".join(
        f"{e(k.replace('_', ' ').capitalize())} {v}" for k, v in s.overdue_by_owner.items()
    )
    holidays = len(cal.holidays)
    pct = "-" if s.on_time_to_day_one_pct is None else f"{s.on_time_to_day_one_pct}%"
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Schedule preview</title>
<style>
body{{margin:0;font:15px/1.5 system-ui,sans-serif;color:#10131a;background:#fff}}
main{{max-width:1400px;margin:0 auto;padding:24px 16px}}
h1{{font-size:30px;margin:0 0 6px}} a{{color:#0b4f8a}}
.m{{color:#5a6070;font-size:13px}}
form{{display:flex;flex-wrap:wrap;gap:12px 18px;align-items:end;padding:14px;background:#f6f7f9;margin:16px 0}}
label{{display:flex;flex-direction:column;font-size:13px;color:#5a6070;gap:3px}}
input,select{{font:15px system-ui;padding:6px 8px;border:1px solid #c5cad3;border-radius:4px;min-height:38px}}
button{{font:15px system-ui;padding:8px 16px;background:#0b4f8a;color:#fff;border:0;border-radius:4px;min-height:38px;cursor:pointer}}
.sum{{display:flex;flex-wrap:wrap;gap:30px;margin:8px 0 18px}}
.big{{font-size:28px;font-weight:700;color:#0b4f8a}} .big.r{{color:#c1121f}}
.scroll{{overflow-x:auto}} table{{border-collapse:collapse;width:100%;min-width:980px}}
th,td{{text-align:left;vertical-align:top;padding:7px 8px;border-bottom:1px solid #dde1e8}}
th{{border-bottom:2px solid #10131a;font-size:13px}} td.c{{white-space:nowrap}} td.n{{text-align:right}}
.h{{display:inline-block;padding:1px 8px;border-radius:9px;font-size:13px;white-space:nowrap}}
</style></head><body><main>
<h1>Schedule preview</h1>
<div class="m">What the engine plans for one joiner, as of the chosen date. No database yet: nothing is saved or sent.
Defaults are the tracker's example joiner. <a href="/">Task catalog</a></div>
<form method="get">
<label>Offer accepted<input type="date" name="offer" value="{offer}"></label>
<label>Date of joining<input type="date" name="doj" value="{doj}"></label>
<label>Status as of<input type="date" name="today" value="{today}"></label>
{sel("Work mode", work_mode, [("wfo", "WFO (office)"), ("wfh", "WFH")])}
{sel("VTS", str(vts).lower(), yn)}
{sel("Fresher", str(fresher).lower(), yn)}
{sel("Senior", senior, [("no", "No"), ("yes", "Yes"), ("unknown", "Not decided")])}
{sel("Finance HR", str(finance_hr).lower(), yn)}
{sel("Hide NA", str(hide_na).lower(), [("false", "Show all"), ("true", "Hide not applicable")])}
<button type="submit">Run</button>
</form>
<div class="sum">
<div><div class="big">{s.applicable}</div>tasks apply</div>
<div><div class="big r">{s.overdue}</div>overdue<br><span class="m">{owners or "none"}</span></div>
<div><div class="big">{s.due_today}</div>due today</div>
<div><div class="big">{s.due_soon}</div>due in 3 days</div>
<div><div class="big">{s.completion_pct}%</div>complete</div>
<div><div class="big">{pct}</div>on time to day one<br><span class="m">target 95%</span></div>
<div><div class="big">{holidays}</div>holidays loaded<br><span class="m">config/holidays.yaml</span></div>
</div>
<div class="scroll"><table><thead><tr><th>ID</th><th>Task</th><th>Owner</th><th>Due date</th>
<th>Health</th><th>Working days late</th><th>Escalation step now</th><th>Waiting on</th></tr></thead>
<tbody>{"".join(trs)}</tbody></table></div>
</main></body></html>"""
