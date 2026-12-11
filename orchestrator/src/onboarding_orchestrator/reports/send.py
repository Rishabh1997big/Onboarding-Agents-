"""Send a report once per period (Cloud Scheduler calls POST /jobs/reports/{kind}).

The report goes through the outbox like every message (Chat for staff with a
Chat ID, otherwise email; shadow mode applies). A job_runs row
`report|<kind>|<period>` makes a second call for the same day, week or month
send nothing, so Scheduler retries are safe.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..clients import ask, get_agent
from ..db import Audience, JobRun
from ..joiners.service import Planner, audit
from ..messaging.outbox import enqueue
from ..messaging.policy import IST
from ..messaging.recipients import recipients
from ..settings import Settings
from .build import RECIPIENTS, Report, build

ACTOR = "reports"


@dataclass
class ReportRun:
    outcome: str  # sent | not_due | already_sent | nobody | disabled
    report: Report | None = None
    outbox_ids: list[int] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)  # roles nobody is set up for


def _add_summary(s: Session, report: Report) -> None:
    """A short summary from the agent on top (its numbers are checked against the
    report); without the agent the report goes as built."""
    out = ask(
        s,
        get_agent(),
        "summarizer",
        {"kind": report.kind, "subject": report.subject, "body": report.body},
    )
    if out is not None:
        top = "\n".join(x for x in (out["headline"], out["body"]) if x)
        report.body = f"{top}\n\n---\n\n{report.body}"


def run_report(
    s: Session, planner: Planner, settings: Settings, kind: str, now: datetime
) -> ReportRun:
    """Build and queue one report if today is its day. Commits."""
    if not settings.enabled:
        return ReportRun("disabled")
    today = now.astimezone(IST).date()
    report = build(s, planner, kind, today)
    if not report.due:
        return ReportRun("not_due", report)
    key = f"report|{kind}|{report.period}"
    if s.scalar(select(JobRun.id).where(JobRun.period_key == key)) is not None:
        return ReportRun("already_sent", report)

    targets, unresolved = [], []
    for role in RECIPIENTS[kind]:
        found = recipients(s, None, role, today, settings)  # fixed staff: no joiner needed
        if not found:
            unresolved.append(role)
        targets += found
    if not targets:
        return ReportRun("nobody", report, unresolved=unresolved)
    _add_summary(s, report)

    claimed = s.execute(
        insert(JobRun)
        .values(job="report", period_key=key, status="sent")
        .on_conflict_do_nothing(index_elements=["period_key"])
        .returning(JobRun.id)
    ).scalar_one_or_none()
    if claimed is None:  # another call got here first
        s.rollback()
        return ReportRun("already_sent", report)
    ids = []
    for rc in dict.fromkeys(targets):
        row = enqueue(
            s,
            key=f"{key}|{rc.address.lower()}",
            channel=rc.channel,
            audience=Audience.STAFF,
            recipient=rc.address,
            payload={"subject": report.subject, "body": report.body, "report": kind},
            send_after=now,
            actor=ACTOR,
        )
        if row is not None:
            ids.append(row.id)
    audit(
        s,
        ACTOR,
        "report",
        key,
        "report_queued",
        {
            "to": [t.address for t in targets],
            "unresolved": unresolved,
            "joiners": report.joiner_ids,
        },
    )
    s.commit()
    return ReportRun("sent", report, ids, unresolved)
