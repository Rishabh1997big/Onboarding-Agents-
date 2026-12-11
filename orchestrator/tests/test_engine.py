"""Engine tests against Task Tracker v2's example joiner.

Joiner Profile in the tracker: offer accepted 07-Dec-2026, DOJ 04-Jan-2027,
WFO, not VTS, fresher, not senior, not Finance/HR, status as of 10-Dec-2026,
empty holiday list.
"""

from datetime import date

import pytest

from onboarding_orchestrator.catalog import load_catalog
from onboarding_orchestrator.engine import (
    EscalationStep,
    Health,
    JoinerProfile,
    TaskState,
    TaskStatus,
    WorkCalendar,
    WorkMode,
    applies,
    assess_joiner,
    due_date,
    load_calendar,
    summarize,
)

D = date
EXAMPLE = JoinerProfile(
    offer_accepted_on=D(2026, 12, 7),
    doj=D(2027, 1, 4),
    work_mode=WorkMode.WFO,
    is_fresher=True,
    is_senior=False,
)
TODAY = D(2026, 12, 10)
NO_HOLIDAYS = WorkCalendar()

# Due Date column of the tracker's Task Tracker sheet. None = blank in the tracker
# (event-driven, monthly, or not applicable to this joiner).
TRACKER_DUE = {
    "ONB-001": D(2026, 12, 7),
    "ONB-002": D(2026, 12, 7),
    "ONB-003": None,
    "ONB-004": D(2026, 12, 8),
    "ONB-005": D(2026, 12, 7),
    "ONB-006": D(2026, 12, 8),
    **{
        c: D(2027, 1, 1)
        for c in [
            "ONB-007",
            "ONB-009",
            "ONB-010",
            "ONB-011",
            "ONB-012",
            "ONB-013",
            "ONB-014",
            "ONB-015",
        ]
    },
    "ONB-008": None,
    **{
        f"ONB-{n:03d}": D(2027, 1, 4)
        for n in [
            16,
            17,
            19,
            20,
            21,
            22,
            23,
            24,
            25,
            26,
            27,
            28,
            29,
            30,
            31,
            32,
            33,
            34,
            36,
            38,
            39,
            40,
            43,
        ]
    },
    "ONB-018": None,
    "ONB-035": D(2027, 1, 6),
    "ONB-037": None,
    "ONB-041": None,
    "ONB-042": D(2027, 1, 11),
    "ONB-044": None,
    "ONB-045": D(2027, 1, 5),
    "ONB-046": D(2027, 1, 5),
    "ONB-047": D(2027, 1, 5),
    "ONB-048": D(2027, 1, 8),
    "ONB-049": D(2027, 1, 8),
    "ONB-050": None,
    "ONB-051": D(2027, 1, 6),
    "ONB-052": D(2027, 1, 6),
    "ONB-053": D(2027, 1, 6),
    "ONB-054": D(2027, 1, 13),
    "ONB-055": None,
    "ONB-056": D(2027, 1, 25),
    "ONB-057": D(2027, 2, 2),
    "ONB-058": None,
    "ONB-059": D(2027, 1, 28),
    "ONB-060": D(2027, 2, 2),
    "ONB-061": D(2027, 2, 17),
    "ONB-062": D(2027, 3, 24),
}


@pytest.fixture(scope="module")
def catalog():
    return load_catalog()


@pytest.fixture(scope="module")
def example(catalog):
    return {a.code: a for a in assess_joiner(catalog, EXAMPLE, TODAY, NO_HOLIDAYS)}


def test_tracker_covers_all_62_named_tasks():
    assert sorted(TRACKER_DUE) == [f"ONB-{n:03d}" for n in range(1, 63)]


def test_every_due_date_matches_tracker(example):
    got = {code: example[code].due_on for code in TRACKER_DUE}
    assert got == TRACKER_DUE


def test_dashboard_figures_match_tracker(example):
    s = summarize(list(example.values()))
    assert s.applicable == 57
    assert s.completed == 0
    assert s.overdue == 5
    assert s.due_today == 0
    assert s.due_soon == 0
    assert s.completion_pct == 0.0
    assert s.on_time_to_day_one_pct == 0.0
    assert s.overdue_by_owner == {
        "hr_ai_agent": 2,
        "pratishtha": 1,
        "recruiter": 1,
        "new_joiner": 1,
    }


def test_overdue_rows_match_tracker(example):
    overdue = {c: a.working_days_late for c, a in example.items() if a.health == Health.OVERDUE}
    assert overdue == {"ONB-001": 3, "ONB-002": 3, "ONB-004": 2, "ONB-005": 3, "ONB-006": 2}
    for code in overdue:
        assert example[code].escalation == EscalationStep.INFORM_PRATISHTHA_AND_SHWETA


def test_health_labels(example):
    assert example["ONB-003"].health == Health.NO_FIXED_DATE
    assert example["ONB-008"].health == Health.NOT_APPLICABLE
    assert example["ONB-063"].health == Health.TO_BE_CONFIRMED
    assert example["ONB-007"].health == Health.UPCOMING


# ---- calendar ---------------------------------------------------------------


def test_working_days_between():
    cal = WorkCalendar()
    assert cal.working_days_between(D(2026, 12, 7), D(2026, 12, 10)) == 3  # Mon -> Thu
    assert cal.working_days_between(D(2026, 12, 11), D(2026, 12, 14)) == 1  # Fri -> Mon
    assert cal.working_days_between(D(2026, 12, 10), D(2026, 12, 10)) == 0


def test_holiday_moves_pre_joining_tasks_earlier(catalog):
    cal = WorkCalendar.with_holidays([D(2027, 1, 1)])
    # Without holidays Stage 2 lands on Fri 1-Jan; with it, Thu 31-Dec.
    assert due_date(catalog.get("ONB-010"), EXAMPLE, cal) == D(2026, 12, 31)


def test_holiday_moves_post_joining_tasks_later(catalog):
    cal = WorkCalendar.with_holidays([D(2027, 1, 25)])
    # Day 20 = Sat 23-Jan -> Mon 25-Jan is a holiday -> Tue 26-Jan.
    assert due_date(catalog.get("ONB-056"), EXAMPLE, cal) == D(2027, 1, 26)


def test_offer_on_weekend_never_due_before_offer(catalog):
    p = JoinerProfile(
        offer_accepted_on=D(2026, 12, 5), doj=D(2027, 1, 4), work_mode=WorkMode.WFH
    )  # Saturday
    assert due_date(catalog.get("ONB-001"), p, NO_HOLIDAYS) == D(2026, 12, 7)


def test_day_of_month_not_moved_for_weekends(catalog):
    p = JoinerProfile(offer_accepted_on=D(2027, 1, 1), doj=D(2027, 2, 1), work_mode=WorkMode.WFH)
    assert due_date(catalog.get("ONB-059"), p, NO_HOLIDAYS) == D(2027, 2, 28)  # a Sunday


def test_doj_after_the_28th_rolls_to_next_month(catalog):
    p = JoinerProfile(offer_accepted_on=D(2027, 1, 1), doj=D(2027, 3, 29), work_mode=WorkMode.WFH)
    assert due_date(catalog.get("ONB-059"), p, NO_HOLIDAYS) == D(2027, 4, 28)


def test_load_calendar_reads_repo_file():
    assert load_calendar().holidays == frozenset()  # empty until HR fills it


# ---- applicability ------------------------------------------------------------


def test_senior_question_is_asked_while_unknown(catalog):
    coffee = catalog.get("ONB-037")
    unknown = JoinerProfile(D(2026, 12, 7), D(2027, 1, 4), WorkMode.WFO)
    assert applies(coffee, unknown)
    assert not applies(coffee, EXAMPLE)  # Pratishtha said "No"


def test_vts_wfh_joiner(catalog):
    p = JoinerProfile(D(2026, 12, 7), D(2027, 1, 4), WorkMode.WFH, is_vts=True, is_senior=False)
    codes = {t.code for t in catalog.active if applies(t, p)}
    assert {"ONB-008", "ONB-018", "ONB-044"} <= codes
    assert "ONB-012" not in codes  # office guide is WFO only
    assert "ONB-049" not in codes  # not a fresher


# ---- status, dependencies, escalation -----------------------------------------


def _one(catalog, code, today, states=None):
    for a in assess_joiner(catalog, EXAMPLE, today, NO_HOLIDAYS, states):
        if a.code == code:
            return a
    raise KeyError(code)


def test_escalation_ladder(catalog):
    # ONB-004 is due Tue 8-Dec.
    assert _one(catalog, "ONB-004", D(2026, 12, 4)).health == Health.UPCOMING  # 4 days
    assert _one(catalog, "ONB-004", D(2026, 12, 6)).health == Health.DUE_SOON  # 2 days
    due = _one(catalog, "ONB-004", D(2026, 12, 8))
    assert (due.health, due.escalation) == (Health.DUE_TODAY, EscalationStep.REMIND_OWNER)
    one = _one(catalog, "ONB-004", D(2026, 12, 9))
    assert one.escalation == EscalationStep.REMIND_AGAIN_INFORM_PRATISHTHA
    two = _one(catalog, "ONB-004", D(2026, 12, 10))
    assert two.escalation == EscalationStep.INFORM_PRATISHTHA_AND_SHWETA


def test_completed_on_time_and_late(catalog):
    on_time = {"ONB-001": TaskState(TaskStatus.COMPLETED, D(2026, 12, 7))}
    late = {"ONB-001": TaskState(TaskStatus.COMPLETED, D(2026, 12, 9))}
    assert _one(catalog, "ONB-001", TODAY, on_time).health == Health.DONE_ON_TIME
    a = _one(catalog, "ONB-001", TODAY, late)
    assert (a.health, a.working_days_late) == (Health.DONE_LATE, 2)


def test_blocked_by_open_dependencies(catalog):
    assert _one(catalog, "ONB-004", TODAY).blocked_by == ("ONB-005",)
    done = {"ONB-005": TaskState(TaskStatus.COMPLETED, D(2026, 12, 7))}
    assert _one(catalog, "ONB-004", TODAY, done).blocked_by == ()


def test_inapplicable_dependency_is_ignored(catalog):
    # ONB-017 depends on ONB-015 only; ONB-018 (VTS) depends on ONB-008 (VTS).
    vts = JoinerProfile(D(2026, 12, 7), D(2027, 1, 4), WorkMode.WFH, is_vts=True)
    okta = next(a for a in assess_joiner(catalog, vts, TODAY, NO_HOLIDAYS) if a.code == "ONB-018")
    assert okta.blocked_by == ("ONB-008",)
    non_vts = _one(catalog, "ONB-017", TODAY)
    assert non_vts.blocked_by == ("ONB-015",)


def test_on_time_percentage(catalog):
    states = {
        "ONB-001": TaskState(TaskStatus.COMPLETED, D(2026, 12, 7)),  # on time
        "ONB-002": TaskState(TaskStatus.COMPLETED, D(2026, 12, 9)),  # late
        "ONB-005": TaskState(TaskStatus.COMPLETED, D(2026, 12, 7)),  # on time
    }
    s = summarize(assess_joiner(catalog, EXAMPLE, TODAY, NO_HOLIDAYS, states))
    # done on time 2 / (done 3 + still overdue 004, 006 = 2) = 40%
    assert s.on_time_to_day_one_pct == 40.0
    assert s.completed == 3


def test_completed_requires_date():
    with pytest.raises(ValueError):
        TaskState(TaskStatus.COMPLETED)


def test_offer_after_doj_rejected():
    with pytest.raises(ValueError):
        JoinerProfile(D(2027, 2, 1), D(2027, 1, 4), WorkMode.WFO)
