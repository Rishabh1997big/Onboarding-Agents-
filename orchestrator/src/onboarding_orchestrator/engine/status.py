"""Health, days late, dependencies and the escalation step for each task."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

from ..catalog.schema import Catalog, Task
from .calendar import WorkCalendar
from .profile import JoinerProfile
from .schedule import applies, due_date

DUE_SOON_DAYS = 3


class TaskStatus(StrEnum):
    NOT_STARTED = "not_started"
    IN_PROGRESS = "in_progress"
    WAITING_FOR_APPROVAL = "waiting_for_approval"
    BLOCKED = "blocked"
    COMPLETED = "completed"


class Health(StrEnum):
    NOT_APPLICABLE = "not_applicable"
    TO_BE_CONFIRMED = "to_be_confirmed"  # placeholders
    NO_FIXED_DATE = "no_fixed_date"  # event-driven or monthly
    DONE_ON_TIME = "done_on_time"
    DONE_LATE = "done_late"
    OVERDUE = "overdue"
    DUE_TODAY = "due_today"
    DUE_SOON = "due_soon"  # within 3 days
    UPCOMING = "upcoming"


class EscalationStep(StrEnum):
    """RULE-02, the standard ladder, in working days."""

    NONE = "none"
    REMIND_OWNER = "remind_owner"  # on the due date
    REMIND_AGAIN_INFORM_PRATISHTHA = "remind_again_inform_pratishtha"  # 1 day late
    INFORM_PRATISHTHA_AND_SHWETA = "inform_pratishtha_and_shweta"  # 2+ days late


@dataclass(frozen=True)
class TaskState:
    status: TaskStatus = TaskStatus.NOT_STARTED
    completed_on: date | None = None

    def __post_init__(self) -> None:
        done = self.status == TaskStatus.COMPLETED
        if done and self.completed_on is None:
            raise ValueError("a completed task needs completed_on (on-time % depends on it)")
        if not done and self.completed_on is not None:
            raise ValueError("completed_on is only for completed tasks")


@dataclass(frozen=True)
class Assessment:
    code: str
    owner: str
    stage: int
    applicable: bool
    due_on: date | None
    status: TaskStatus
    health: Health
    working_days_late: int | None
    escalation: EscalationStep
    blocked_by: tuple[str, ...] = field(default=())


def assess_joiner(
    catalog: Catalog,
    profile: JoinerProfile,
    today: date,
    cal: WorkCalendar,
    states: Mapping[str, TaskState] | None = None,
) -> list[Assessment]:
    """Assess every catalog task for one joiner as of `today`."""
    states = states or {}
    applicable = {t.code: applies(t, profile) for t in catalog.tasks}
    return [_assess(t, profile, today, cal, states, applicable) for t in catalog.tasks]


def _assess(
    t: Task,
    p: JoinerProfile,
    today: date,
    cal: WorkCalendar,
    states: Mapping[str, TaskState],
    applicable: Mapping[str, bool],
) -> Assessment:
    state = states.get(t.code, TaskState())

    def result(
        health: Health,
        due: date | None = None,
        late: int | None = None,
        step: EscalationStep = EscalationStep.NONE,
        blocked: tuple[str, ...] = (),
    ) -> Assessment:
        return Assessment(
            t.code,
            t.owner,
            t.stage,
            applicable[t.code],
            due,
            state.status,
            health,
            late,
            step,
            blocked,
        )

    if t.placeholder:
        return result(Health.TO_BE_CONFIRMED)
    if not applicable[t.code]:
        return result(Health.NOT_APPLICABLE)

    blocked = tuple(
        d
        for d in t.depends_on
        if applicable.get(d) and states.get(d, TaskState()).status != TaskStatus.COMPLETED
    )
    due = due_date(t, p, cal)

    if state.status == TaskStatus.COMPLETED:
        assert state.completed_on is not None
        if due is None:
            return result(Health.DONE_ON_TIME, blocked=())
        late = cal.working_days_between(due, state.completed_on)
        return result(
            Health.DONE_LATE if state.completed_on > due else Health.DONE_ON_TIME, due, late
        )

    if due is None:
        return result(Health.NO_FIXED_DATE, blocked=blocked)

    late = cal.working_days_between(due, today)
    if today > due:
        step = (
            EscalationStep.INFORM_PRATISHTHA_AND_SHWETA
            if late >= 2
            else EscalationStep.REMIND_AGAIN_INFORM_PRATISHTHA
            if late == 1
            else EscalationStep.NONE
        )  # late on a non-working day only
        return result(Health.OVERDUE, due, late, step, blocked)
    if today == due:
        return result(Health.DUE_TODAY, due, 0, EscalationStep.REMIND_OWNER, blocked)
    if (due - today).days <= DUE_SOON_DAYS:
        return result(Health.DUE_SOON, due, 0, blocked=blocked)
    return result(Health.UPCOMING, due, 0, blocked=blocked)


@dataclass(frozen=True)
class Summary:
    """The tracker's Dashboard figures for one joiner."""

    applicable: int
    completed: int
    overdue: int
    due_today: int
    due_soon: int
    no_fixed_date: int
    completion_pct: float
    on_time_to_day_one_pct: float | None
    overdue_by_owner: Mapping[str, int]


def summarize(assessments: list[Assessment]) -> Summary:
    app = [a for a in assessments if a.applicable]
    h = Counter(a.health for a in app)
    completed = h[Health.DONE_ON_TIME] + h[Health.DONE_LATE]
    # Target 95%: stages 1-3, done on time / (done + overdue).
    early = [a for a in app if a.stage in (1, 2, 3)]
    on_time = sum(a.health == Health.DONE_ON_TIME for a in early)
    measured = sum(
        a.health in (Health.DONE_ON_TIME, Health.DONE_LATE, Health.OVERDUE) for a in early
    )
    return Summary(
        applicable=len(app),
        completed=completed,
        overdue=h[Health.OVERDUE],
        due_today=h[Health.DUE_TODAY],
        due_soon=h[Health.DUE_SOON],
        no_fixed_date=h[Health.NO_FIXED_DATE],
        completion_pct=round(100 * completed / len(app), 1) if app else 0.0,
        on_time_to_day_one_pct=round(100 * on_time / measured, 1) if measured else None,
        overdue_by_owner=dict(Counter(a.owner for a in app if a.health == Health.OVERDUE)),
    )
