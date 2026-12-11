"""onboarding-orchestrator FastAPI app.

For now it serves the task catalog (`/`, `/api/tasks`), the engine's
schedule preview (`/preview`, `/api/preview`) and `/healthz` for Cloud Run.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from html import escape

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse

from .catalog import Task, get_catalog
from .joiners.api import router as joiners_router
from .preview import router as preview_router


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    # Fail fast: a bad tasks.yaml stops the service from starting.
    get_catalog()
    yield


app = FastAPI(title="onboarding-orchestrator", version="0.1.0", lifespan=lifespan)
app.include_router(preview_router)
app.include_router(joiners_router)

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


@app.get("/api/tasks")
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


@app.get("/api/tasks/{code}")
def get_task(code: str) -> dict:
    try:
        return get_catalog().get(code.upper()).model_dump(mode="json")
    except KeyError:
        raise HTTPException(status_code=404, detail=f"unknown task {code}") from None


def _label(role: str) -> str:
    return role.replace("_", " ").capitalize()


def _row(t: Task) -> str:
    e = escape
    timing = e(t.timing.text)
    if t.timing.offset_days is not None:
        anchor = "offer" if t.timing.anchor == "offer_accepted" else "DOJ"
        timing += f'<br><span class="m">{anchor} {t.timing.offset_days:+d} days</span>'
    if t.timing.time:
        timing += f'<span class="m"> at {e(t.timing.time)}</span>'
    who = ", ".join(_label(r) for r in t.to)
    if t.cc:
        who += f'<br><span class="m">cc {e(", ".join(_label(r) for r in t.cc))}</span>'
    flags = []
    if t.applies_to not in ("all", "tbc"):
        flags.append(f'<span class="tag">{e(t.applies_to.upper())} only</span>')
    if t.needs_approval:
        flags.append(
            f'<span class="tag ap">Needs {e(", ".join(_label(r) for r in t.approver))}</span>'
        )
    if t.serious_problem:
        flags.append('<span class="tag sp">Serious problem</span>')
    if t.readiness_item:
        flags.append('<span class="tag rd">Readiness check</span>')
    deps = ", ".join(t.depends_on) or ""
    cls = ' class="ph"' if t.placeholder else ""
    return (
        f"<tr{cls}><td class='c'>{e(t.code)}</td>"
        f"<td><b>{e(t.name)}</b><br><span class='m'>{e(t.agent_action)}</span>"
        f"{'<br>' + ' '.join(flags) if flags else ''}</td>"
        f"<td>{e(EXECUTION[t.execution])}</td>"
        f"<td>{e(_label(t.owner))}</td>"
        f"<td>{timing}</td>"
        f"<td>{who}</td>"
        f"<td class='c'>{e(deps)}</td>"
        f"<td>{e(t.priority.capitalize())}</td></tr>"
    )


@app.get("/", response_class=HTMLResponse)
def catalog_page() -> str:
    cat = get_catalog()
    active = cat.active
    by_stage = Counter(t.stage for t in active)
    by_exec = Counter(t.execution for t in active)
    sections = []
    for stage in (1, 2, 3, 4, 0):
        tasks = [t for t in cat.tasks if t.stage == stage]
        rows = "".join(_row(t) for t in tasks)
        sections.append(
            f'<h2 id="s{stage}">{escape(STAGES[stage])} <span class="m">({len(tasks)})</span></h2>'
            "<div class='scroll'><table><thead><tr><th>ID</th><th>Task and agent action</th>"
            "<th>Kind of help</th><th>Owner</th><th>Timing</th><th>Sent to</th>"
            f"<th>Depends on</th><th>Priority</th></tr></thead><tbody>{rows}</tbody></table></div>"
        )
    kinds = "".join(f"<li>{escape(EXECUTION[k])}: <b>{v}</b></li>" for k, v in by_exec.items())
    nav = " · ".join(
        f'<a href="#s{s}">{escape(STAGES[s].split(" - ")[0])}</a>' for s in (1, 2, 3, 4, 0)
    )
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Onboarding task catalog</title>
<style>
body{{margin:0;font:15px/1.5 system-ui,sans-serif;color:#10131a;background:#fff}}
main{{max-width:1400px;margin:0 auto;padding:24px 16px}}
h1{{font-size:30px;margin:0 0 6px}} h2{{font-size:20px;margin:32px 0 8px}}
.m{{color:#5a6070;font-size:13px;font-weight:400}}
.sum{{display:flex;flex-wrap:wrap;gap:28px;margin:14px 0}} .sum ul{{margin:0;padding-left:18px}}
.big{{font-size:28px;font-weight:700;color:#0b4f8a}}
.scroll{{overflow-x:auto}} table{{border-collapse:collapse;width:100%;min-width:1000px}}
th,td{{text-align:left;vertical-align:top;padding:8px;border-bottom:1px solid #dde1e8}}
th{{border-bottom:2px solid #10131a;font-size:13px}} td.c{{white-space:nowrap}}
tr.ph td{{background:#fff7e0}}
.tag{{display:inline-block;font-size:12px;padding:1px 7px;border-radius:9px;background:#e8f0f8;color:#0b4f8a;margin-top:4px}}
.tag.ap{{background:#eef6ee;color:#1d6b2f}} .tag.sp{{background:#fbeaeb;color:#c1121f}} .tag.rd{{background:#f3ecfa;color:#5b2a86}}
a{{color:#0b4f8a}}
</style></head><body><main>
<h1>Onboarding task catalog</h1>
<div class="m">Read-only view of config/tasks.yaml (version {cat.version}) · JSON at <a href="/api/tasks">/api/tasks</a> · <a href="/preview">Schedule preview</a></div>
<div class="sum">
<div><div class="big">{len(active)}</div>named tasks<br><span class="m">+ {len(cat.tasks) - len(active)} placeholders</span></div>
<div><div class="big">{by_stage[1]} / {by_stage[2]} / {by_stage[3]} / {by_stage[4]}</div>by stage 1 / 2 / 3 / 4</div>
<div><ul>{kinds}</ul></div>
</div>
<div>{nav}</div>
{"".join(sections)}
</main></body></html>"""
