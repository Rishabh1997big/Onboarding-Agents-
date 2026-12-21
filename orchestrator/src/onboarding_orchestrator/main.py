"""onboarding-orchestrator FastAPI app.

Serves the task catalog (`/`, `/api/tasks`), the schedule preview (`/preview`), the HR
pages (`/joiners`, `/joiners/{id}`, `/approvals`: pages.py),
the dashboard APIs (signed-in staff only, security/dashboard.py), the routes
Cloud Tasks / Scheduler / the Chat router call (OIDC), and `/healthz` (open).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from html import escape

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse

from .approvals.api import router as approvals_router
from .catalog import Task, get_catalog
from .joiners.api import router as joiners_router
from .joiners.sheet_sync import router as sheet_sync_router
from .messaging.api import router as tasks_router
from .messaging.peer import router as peer_router
from .messaging.replies import router as events_router
from .pages import router as pages_router
from .people.api import router as people_router
from .preview import router as preview_router
from .reports.api import router as reports_router
from .security import get_viewer
from .ui import badge, icon, layout, role_label, rule, stat_card


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    # Fail fast: a bad tasks.yaml stops the service from starting.
    get_catalog()
    yield


app = FastAPI(title="onboarding-orchestrator", version="0.1.0", lifespan=lifespan)
STAFF = [Depends(get_viewer)]
app.include_router(preview_router, dependencies=STAFF)
app.include_router(pages_router, dependencies=STAFF)
app.include_router(joiners_router)
app.include_router(people_router)
app.include_router(approvals_router)
app.include_router(tasks_router)
app.include_router(reports_router)
app.include_router(events_router)
app.include_router(peer_router)
app.include_router(sheet_sync_router)

STAGES = {
    1: "Stage 1 - Offer accepted",
    2: "Stage 2 - Before first day",
    3: "Stage 3 - First day",
    4: "Stage 4 - First three months",
    0: "Unitemized - confirm with HR",
}
EXECUTION = {
    "agent_does_it": "Agent does it",
    "agent_prepares_person_approves": "Agent prepares, a person approves",
    "person_does_agent_reminds": "A person does it, the agent reminds",
    "person_decides": "A person decides",
    "tbc": "To be confirmed",
}


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/tasks", dependencies=STAFF)
def list_tasks(
    stage: int | None = Query(default=None, ge=0, le=4),
    include_placeholders: bool = True,
) -> list[dict]:
    tasks = get_catalog().tasks
    return [
        t.model_dump(mode="json")
        for t in tasks
        if (stage is None or t.stage == stage) and (include_placeholders or not t.placeholder)
    ]


@app.get("/api/tasks/{code}", dependencies=STAFF)
def get_task(code: str) -> dict:
    try:
        return get_catalog().get(code.upper()).model_dump(mode="json")
    except KeyError:
        raise HTTPException(status_code=404, detail=f"unknown task {code}") from None


def _label(role: str) -> str:
    return role_label(role)


def _row(t: Task) -> str:
    e = escape
    timing = e(t.timing.text)
    if t.timing.offset_days is not None:
        anchor = "offer" if t.timing.anchor == "offer_accepted" else "DOJ"
        timing += f'<br><span class="m">{anchor} {t.timing.offset_days:+d} days</span>'
    if t.timing.time:
        timing += f'<span class="m"> at {e(t.timing.time)}</span>'
    who = e(", ".join(_label(r) for r in t.to))
    if t.cc:
        who += f'<br><span class="m">cc {e(", ".join(_label(r) for r in t.cc))}</span>'
    flags = []
    if t.applies_to not in ("all", "tbc"):
        flags.append(badge(f"{t.applies_to.upper()} only", "cyan"))
    if t.needs_approval:
        flags.append(badge(f"Needs {', '.join(_label(r) for r in t.approver)}", "green", dot=True))
    if t.serious_problem:
        flags.append(badge("Serious problem", "red", dot=True))
    if t.readiness_item:
        flags.append(badge("Readiness check", "blue"))
    if t.placeholder:
        flags.append(badge("To be confirmed", "amber", dot=True))
    tone = {"high": "red", "medium": "amber"}.get(t.priority, "grey")
    return (
        f"<tr{' class=dim' if t.placeholder else ''}><td class='code'>{e(t.code)}</td>"
        f"<td><b>{e(t.name)}</b><br><span class='m'>{e(t.agent_action)}</span>"
        f"{'<div>' + ''.join(flags) + '</div>' if flags else ''}</td>"
        f"<td>{e(EXECUTION[t.execution])}</td>"
        f"<td>{e(_label(t.owner))}</td>"
        f"<td>{timing}</td>"
        f"<td>{who}</td>"
        f"<td class='code'>{e(', '.join(t.depends_on)) or '<span class=m>-</span>'}</td>"
        f"<td>{badge(t.priority.capitalize(), tone)}</td></tr>"
    )


@app.get("/", response_class=HTMLResponse, dependencies=STAFF)
def catalog_page() -> str:
    cat = get_catalog()
    active = cat.active
    by_stage = Counter(t.stage for t in cat.tasks)
    by_exec = Counter(t.execution for t in active)
    order = [s for s in (1, 2, 3, 4, 0) if by_stage[s]]  # no empty "Unitemized" tab
    tabs = "".join(
        f'<a href="#s{s}">{escape(STAGES[s].split(" - ")[0])}'
        f'<span class="count">{by_stage[s]}</span></a>'
        for s in order
    )
    sections = []
    for stage in order:
        rows = "".join(_row(t) for t in cat.tasks if t.stage == stage)
        sections.append(
            f'<section id="s{stage}">{rule(STAGES[stage])}'
            '<div class="table"><div class="scroll"><table style="min-width:1100px"><thead><tr>'
            "<th>ID</th><th>Task and agent action</th><th>Kind of help</th><th>Owner</th>"
            "<th>Timing</th><th>Sent to</th><th>Depends on</th><th>Priority</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></div></div></section>"
        )
    kinds = "<br>".join(f"{escape(EXECUTION[k])}: <b>{v}</b>" for k, v in by_exec.most_common())
    cards = (
        '<div class="cards">'
        + stat_card("Tasks", len(active), "Every step the onboarding document names", hero=True)
        + stat_card(
            "By stage",
            " / ".join(str(by_stage[s]) for s in (1, 2, 3, 4)),
            "Stage 1 / 2 / 3 / 4",
            tone="blue",
        )
        + f'<div class="card"><div class="label">Kind of help</div><div class="note">{kinds}</div></div>'
        + "</div>"
    )
    body = f'{cards}<div class="tabs" style="margin-top:32px">{tabs}</div>{"".join(sections)}'
    return layout(
        "Task Catalog",
        "catalog",
        body,
        subtitle=f"Read-only view of config/tasks.yaml (version {cat.version}) · "
        '<a href="/api/tasks">JSON</a>',
        actions=f'<a class="btn" href="/preview">Schedule Preview {icon("arrow")}</a>',
    )
