"""The scheduled reports (tracker sheet "Agent Reports & Rules", RPT-02..05).

  daily      RPT-02  Pratishtha                     9:30, working days
             steps due today, late steps, approvals waiting, joiners starting in 7 days
  readiness  RPT-03  Pratishtha, Shweta             17:00, the working day before joining
             green / red per readiness item (laptop, email + forms + documents,
             laptop agreement, training plan) for each joiner starting next
  weekly     RPT-04  Shweta                         Monday 10:00 (first working day of the week)
             joiners in progress, late steps by person, open background checks
  monthly    RPT-05  Shweta, Niranjan, Vidit        first working day of the month
             last month: steps done on time, steps most often late, joiner feedback

RPT-01 (the live tracker) is the dashboard itself. Text is plain and fixed for now;
the agent service will write the summary later. Building a report changes nothing;
messaging is in reports/send.py.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..approvals.service import pending
from ..catalog.schema import ReadinessItem
from ..db import Joiner, JoinerStatus, Person, TaskInstance
from ..engine import Assessment, Health, TaskStatus
from ..joiners.service import Planner, assess
from ..people.roles import JOINER_PEOPLE
from ..ui import role_label

KINDS = ("daily", "readiness", "weekly", "monthly")
RECIPIENTS: dict[str, tuple[str, ...]] = {
    "daily": ("pratishtha",),
    "readiness": ("pratishtha", "shweta"),
    "weekly": ("shweta",),
    "monthly": ("shweta", "niranjan", "vidit"),
}
READINESS = {
    ReadinessItem.LAPTOP_DISPATCHED: "Laptop sent",
    ReadinessItem.EMAIL_FORMS_DOCUMENTS: "Email account, forms and documents",
    ReadinessItem.LAPTOP_AGREEMENT: "Laptop agreement signed",
    ReadinessItem.TRAINING_PLAN: "Training plan ready",
}
BACKGROUND_CHECK = "ONB-003"
FEEDBACK = "ONB-061"
SOON_DAYS = 7
TOP_LATE = 5


@dataclass
class Report:
    kind: str
    period: str  # once-only key part: 2026-12-11, 2026-W50, 2026-11
    due: bool  # False: not the day for it (the scheduler called anyway)
    subject: str = ""
    body: str = ""
    joiner_ids: list[int] = field(default_factory=list)
    why_not: str = ""


def _day(d: date) -> str:
    return f"{d:%a %d %b %Y}"


def _short(d: date) -> str:
    return f"{d:%a %d %b}"


def _section(title: str, lines: list[str]) -> str:
    return f"{title} ({len(lines)})\n" + ("\n".join(lines) if lines else "- none")


class _Names:
    """Who holds a role, by name, for 'late steps by person'."""

    def __init__(self, s: Session) -> None:
        self.s = s
        self.fixed: dict[str, str] = {}

    def of(self, j: Joiner, role: str) -> str:
        if role in JOINER_PEOPLE:
            pid = getattr(j, JOINER_PEOPLE[role])
            p = self.s.get(Person, pid) if pid else None
            return p.name if p else f"{role_label(role)} (not assigned)"
        if role == "new_joiner":
            return f"{j.name} (joiner)"
        if role not in self.fixed:
            p = self.s.scalar(
                select(Person).where(Person.roles.contains([role])).order_by(Person.id)
            )
            self.fixed[role] = p.name if p else role_label(role)
        return self.fixed[role]


def _joiners(s: Session, *statuses: JoinerStatus) -> list[Joiner]:
    q = select(Joiner).options(selectinload(Joiner.tasks)).order_by(Joiner.doj, Joiner.id)
    if statuses:
        q = q.where(Joiner.status.in_(statuses))
    return list(s.scalars(q))


def _first_working_day(planner: Planner, start: date) -> date:
    return planner.calendar.on_or_after(start)


def build(s: Session, planner: Planner, kind: str, today: date) -> Report:
    if kind not in KINDS:
        raise ValueError(f"unknown report {kind!r}; known: {', '.join(KINDS)}")
    return {"daily": daily, "readiness": readiness, "weekly": weekly, "monthly": monthly}[kind](
        s, planner, today
    )


# ---- RPT-02 daily ------------------------------------------------------------------


def daily(s: Session, planner: Planner, today: date) -> Report:
    r = Report("daily", today.isoformat(), planner.calendar.is_working_day(today))
    if not r.due:
        r.why_not = "not a working day"
    names = _Names(s)
    due_today: list[str] = []
    late: list[tuple[int, str]] = []
    soon: list[str] = []
    for j in _joiners(s, JoinerStatus.ACTIVE):
        rows, summary = assess(j, planner, today)
        for a in rows:
            if not a.applicable:
                continue
            what = f"{j.name}: {a.code} {_name(planner, a)} - {names.of(j, a.owner)}"
            if a.health == Health.DUE_TODAY:
                due_today.append(f"- {what}")
            elif a.health == Health.OVERDUE:
                late.append((a.working_days_late or 0, f"- {what}, {_late(a)}"))
        if today < j.doj <= today + timedelta(days=SOON_DAYS):
            r.joiner_ids.append(j.id)
            soon.append(
                f"- {j.name}, {_short(j.doj)}: {summary.completion_pct:g}% done, "
                f"{summary.overdue} late"
            )
    waiting = []
    for a in pending(s):
        inst = s.get(TaskInstance, a.task_instance_id)
        j = s.get(Joiner, inst.joiner_id) if inst else None
        if inst is None or j is None or j.status != JoinerStatus.ACTIVE:
            continue
        state = "on hold" if a.decision == "hold" else "waiting"
        waiting.append(
            f"- {j.name}: {inst.task_code} {planner.catalog.get(inst.task_code).name}, "
            f"{state} since {_short(a.created_at.date())}"
        )
    late.sort(key=lambda x: -x[0])
    r.subject = (
        f"Onboarding today: {len(due_today)} due, {len(late)} late, {len(waiting)} approvals"
    )
    r.body = "\n\n".join(
        [
            f"Daily summary, {_day(today)}",
            _section("Due today", due_today),
            _section("Late", [x for _, x in late]),
            _section("Approvals waiting", waiting),
            _section(f"Joining in the next {SOON_DAYS} days", soon),
        ]
    )
    return r


def _name(planner: Planner, a: Assessment) -> str:
    return planner.catalog.get(a.code).name


def _late(a: Assessment) -> str:
    n = a.working_days_late or 0
    return f"{n} working day{'s' if n != 1 else ''} late" if n else "late"


# ---- RPT-03 readiness ----------------------------------------------------------------


def readiness(s: Session, planner: Planner, today: date) -> Report:
    """For joiners whose last working day before joining is today."""
    cal = planner.calendar
    starting = [
        j
        for j in _joiners(s, JoinerStatus.ACTIVE)
        if j.doj > today and cal.on_or_before(j.doj - timedelta(days=1)) == today
    ]
    r = Report("readiness", today.isoformat(), bool(starting) and cal.is_working_day(today))
    if not r.due:
        r.why_not = "nobody joins on the next working day"
    items = [t for t in planner.catalog.active if t.readiness_item is not None]
    blocks, reds = [], 0
    for j in starting:
        r.joiner_ids.append(j.id)
        tasks = {t.task_code: t for t in j.tasks}
        lines = []
        for t in items:
            inst = tasks.get(t.code)
            if inst is None or not inst.applicable:
                continue
            ok = inst.status == TaskStatus.COMPLETED
            reds += not ok
            state = "GREEN" if ok else f"RED ({inst.status.value.replace('_', ' ')})"
            lines.append(f"- {READINESS[t.readiness_item]}: {state} [{t.code}]")
        blocks.append(f"{j.name}, joining {_day(j.doj)}\n" + "\n".join(lines))
    first = _short(starting[0].doj) if starting else ""
    r.subject = (
        f"First-day readiness for {first}: " + (f"{reds} red" if reds else "all green")
        if starting
        else "First-day readiness: nobody joins next"
    )
    r.body = "\n\n".join([f"First-day readiness check, {_day(today)}", *blocks]) + (
        "\n\nRed items need action before the joining day." if reds else ""
    )
    return r


# ---- RPT-04 weekly -------------------------------------------------------------------


def weekly(s: Session, planner: Planner, today: date) -> Report:
    year, week, _ = today.isocalendar()
    monday = today - timedelta(days=today.weekday())
    first = _first_working_day(planner, monday)
    r = Report("weekly", f"{year}-W{week:02d}", today == first)
    if not r.due:
        r.why_not = f"the weekly summary goes on {_short(first)}"
    names = _Names(s)
    progress, by_person = [], defaultdict(list)
    for j in _joiners(s, JoinerStatus.ACTIVE):
        rows, summary = assess(j, planner, today)
        r.joiner_ids.append(j.id)
        stage = "joined" if j.doj <= today else f"joins {_short(j.doj)}"
        progress.append(
            f"- {j.name} ({stage}): {summary.completion_pct:g}% done, {summary.overdue} late"
        )
        for a in rows:
            if a.applicable and a.health == Health.OVERDUE:
                by_person[names.of(j, a.owner)].append(f"{j.name} {a.code} ({_late(a)})")
    late = [
        f"- {who} ({len(items)}): " + "; ".join(items)
        for who, items in sorted(by_person.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    ]
    checks = []
    for j in _joiners(s, JoinerStatus.ACTIVE):
        inst = next((t for t in j.tasks if t.task_code == BACKGROUND_CHECK), None)
        if inst is None or not inst.applicable or inst.status == TaskStatus.COMPLETED:
            continue
        data = inst.data or {}
        state = (
            {"hold": "on hold", "concern_found": "concern raised"}.get(inst.outcome or "", "")
            or ("result in, waiting for a decision" if data.get("report_file_id") else "")
            or "no result yet"
        )
        checks.append(f"- {j.name} (joins {_short(j.doj)}): {state}")
    r.subject = (
        f"Onboarding this week: {len(progress)} joiners, "
        f"{sum(len(v) for v in by_person.values())} late steps"
    )
    r.body = "\n\n".join(
        [
            f"Weekly summary, week of {_day(monday)}",
            _section("Joiners in progress", progress),
            _section("Late steps by person", late),
            _section("Open background checks", checks),
        ]
    )
    return r


# ---- RPT-05 monthly ------------------------------------------------------------------


def monthly(s: Session, planner: Planner, today: date) -> Report:
    """About last month, sent on the first working day of this one."""
    this_month = today.replace(day=1)
    start = (this_month - timedelta(days=1)).replace(day=1)
    r = Report("monthly", f"{start:%Y-%m}", today == _first_working_day(planner, this_month))
    if not r.due:
        r.why_not = "the monthly report goes on the first working day of the month"
    on_time = late = 0
    late_by_task: Counter[str] = Counter()
    started, happy, unhappy = [], 0, []
    everyone = _joiners(s, JoinerStatus.ACTIVE, JoinerStatus.COMPLETED)
    for j in everyone:
        if start <= j.doj < this_month:
            started.append(j.name)
            r.joiner_ids.append(j.id)
        rows, _ = assess(j, planner, today)
        for a in rows:
            if not a.applicable or a.due_on is None or not (start <= a.due_on < this_month):
                continue
            if a.health == Health.DONE_ON_TIME:
                on_time += 1
            elif a.health in (Health.DONE_LATE, Health.OVERDUE):
                late += 1
                late_by_task[a.code] += 1
        fb = next((t for t in j.tasks if t.task_code == FEEDBACK), None)
        if fb is not None and fb.outcome_at and start <= fb.outcome_at.date() < this_month:
            if fb.outcome == "unhappy":
                unhappy.append(j.name)
            elif fb.outcome == "happy":
                happy += 1
    measured = on_time + late
    pct = f"{round(100 * on_time / measured)}%" if measured else "no steps were due"
    top = [
        f"- {code} {planner.catalog.get(code).name}: late {n} time{'s' if n != 1 else ''}"
        for code, n in late_by_task.most_common(TOP_LATE)
    ]
    feedback = [f"- Happy: {happy}", f"- Unhappy: {len(unhappy)}"] + [
        f"  - {name}" for name in unhappy
    ]
    r.subject = f"Onboarding in {start:%B %Y}: {pct} of steps on time"
    r.body = "\n\n".join(
        [
            f"Monthly report, {start:%B %Y}",
            f"Steps done on time: {on_time} of {measured} ({pct}); target 95%.",
            f"New joiners who started: {len(started)}"
            + (f" ({', '.join(started)})" if started else ""),
            _section("Steps most often late", top),
            "New joiner feedback (3-question survey)\n" + "\n".join(feedback),
        ]
    )
    return r
