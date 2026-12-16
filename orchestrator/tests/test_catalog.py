"""Checks the task catalog against the numbers in Task Tracker v2.

Expected figures come from the tracker's Dashboard sheet (example joiner:
WFO, not VTS, fresher, not senior, not Finance/HR) and its Open Questions #1.
"""

from collections import Counter

import pytest
from pydantic import ValidationError

from onboarding_orchestrator.catalog import Catalog, load_catalog
from onboarding_orchestrator.catalog.schema import AppliesTo, Execution


@pytest.fixture(scope="module")
def catalog() -> Catalog:
    return load_catalog()


def test_all_62_codes_in_order(catalog):
    assert [t.code for t in catalog.tasks] == [f"ONB-{n:03d}" for n in range(1, 63)]


def test_no_placeholders(catalog):
    # HR (2026-12-15): skip the 5 steps the PDF counts but never names.
    assert len(catalog.active) == 62
    assert not [t.code for t in catalog.tasks if t.placeholder]


def test_stage_counts(catalog):
    assert Counter(t.stage for t in catalog.active) == {1: 6, 2: 9, 3: 29, 4: 18}


def test_execution_counts_match_pdf_tables(catalog):
    # The PDF's summary says 29/10/26/2 (= 67); its own tables give these (= 62).
    # HR said to skip the 5 unnamed steps, so these are final.
    assert Counter(t.execution for t in catalog.active) == {
        Execution.AGENT_DOES_IT: 31,
        Execution.AGENT_PREPARES: 9,
        Execution.PERSON_DOES: 20,
        Execution.PERSON_DECIDES: 2,
    }


def test_conditional_tasks(catalog):
    by_rule = {}
    for t in catalog.active:
        by_rule.setdefault(t.applies_to, []).append(t.code)
    assert by_rule[AppliesTo.VTS] == ["ONB-008", "ONB-018", "ONB-044"]
    assert by_rule[AppliesTo.WFO] == ["ONB-012"]
    assert by_rule[AppliesTo.FRESHER] == ["ONB-049"]
    assert by_rule[AppliesTo.SENIOR] == ["ONB-037"]
    assert by_rule[AppliesTo.FINANCE_HR] == ["ONB-050"]


def _example_joiner_tasks(catalog):
    applies = {AppliesTo.ALL, AppliesTo.WFO, AppliesTo.FRESHER}
    return [t for t in catalog.active if t.applies_to in applies]


def test_example_joiner_gets_57_tasks(catalog):
    assert len(_example_joiner_tasks(catalog)) == 57


def test_owner_counts_match_tracker_dashboard(catalog):
    owners = Counter(t.owner for t in _example_joiner_tasks(catalog))
    assert owners == {
        "hr_ai_agent": 16,
        "pratishtha": 13,
        "shweta": 4,
        "recruiter": 4,
        "new_joiner": 6,
        "manager": 5,
        "partap": 2,
        "akash": 1,
        "apurva": 1,
        "vidit": 1,
        "balram": 1,
        "pradeep": 1,
        "abhishek_tanwar": 2,
    }


def test_tasks_needing_a_decision_for_example_joiner(catalog):
    codes = [t.code for t in _example_joiner_tasks(catalog) if t.needs_approval]
    # The tracker dashboard shows "Approvals pending 9": these minus ONB-039.
    # ONB-039 names the manager as decider (group needed: Yes/No) but the
    # tracker's Approval Status column marks it "Not Required".
    assert codes == [
        "ONB-003",
        "ONB-012",
        "ONB-013",
        "ONB-020",
        "ONB-021",
        "ONB-022",
        "ONB-038",
        "ONB-039",
        "ONB-045",
        "ONB-049",
    ]


def test_readiness_items(catalog):
    items = {t.readiness_item: t.code for t in catalog.active if t.readiness_item}
    assert items == {
        "laptop_dispatched": "ONB-015",
        "email_forms_documents": "ONB-010",
        "laptop_agreement": "ONB-009",
        "training_plan": "ONB-007",
    }


def test_serious_problem_triggers(catalog):
    assert [t.code for t in catalog.active if t.serious_problem] == [
        "ONB-003",
        "ONB-017",
        "ONB-020",
    ]


@pytest.mark.parametrize(
    ("code", "anchor", "offset"),
    [
        ("ONB-001", "offer_accepted", 0),
        ("ONB-004", "offer_accepted", 1),
        ("ONB-008", "doj", -5),
        ("ONB-015", "doj", -2),
        ("ONB-035", "doj", 2),
        ("ONB-042", "doj", 6),
        ("ONB-054", "doj", 9),
        ("ONB-056", "doj", 19),
        ("ONB-061", "doj", 44),
        ("ONB-062", "doj", 79),
    ],
)
def test_timing_offsets(catalog, code, anchor, offset):
    t = catalog.get(code).timing
    assert (t.anchor, t.offset_days) == (anchor, offset)


def test_fixed_times(catalog):
    times = {t.code: t.timing.time for t in catalog.active if t.timing.time}
    assert times == {"ONB-016": "10:00", "ONB-017": "10:30", "ONB-038": "15:00"}


def test_undated_tasks(catalog):
    undated = [t.code for t in catalog.active if t.timing.offset_days is None]
    assert undated == ["ONB-003", "ONB-041", "ONB-055", "ONB-058", "ONB-059"]


# ---- the schema rejects bad catalogs ---------------------------------------


def _task(**over):
    base = {
        "code": "ONB-001",
        "name": "x",
        "stage": 1,
        "execution": "agent_does_it",
        "owner": "hr_ai_agent",
        "applies_to": "all",
        "priority": "high",
        "timing": {"anchor": "doj", "offset_days": 0, "basis": "pdf", "text": "x"},
        "to": ["new_joiner"],
        "agent_action": "x",
    }
    return base | over


RULES = {
    "escalation": {
        "on_due": ["owner"],
        "one_day_late": ["owner", "pratishtha"],
        "two_days_late": ["pratishtha", "shweta"],
    },
    "serious_problem_to": ["shweta", "niranjan"],
    "last_days_before_joining": {"enabled": False, "days_before_doj": 3, "note": "x"},
}


def _catalog(*tasks) -> dict:
    return {"version": 1, "rules": RULES, "tasks": list(tasks)}


def test_rejects_unknown_role():
    with pytest.raises(ValidationError, match="unknown owner"):
        Catalog.model_validate(_catalog(_task(owner="ceo")))


def test_rejects_unknown_dependency():
    with pytest.raises(ValidationError, match="unknown tasks"):
        Catalog.model_validate(_catalog(_task(depends_on=["ONB-099"])))


def test_rejects_dependency_cycle():
    tasks = [
        _task(code="ONB-001", depends_on=["ONB-002"]),
        _task(code="ONB-002", depends_on=["ONB-001"]),
    ]
    with pytest.raises(ValidationError, match="cycle"):
        Catalog.model_validate(_catalog(*tasks))


def test_rejects_doj_anchor_without_offset():
    bad = _task(timing={"anchor": "doj", "basis": "pdf", "text": "x"})
    with pytest.raises(ValidationError, match="offset_days"):
        Catalog.model_validate(_catalog(bad))


def test_rejects_unknown_field():
    with pytest.raises(ValidationError):
        Catalog.model_validate(_catalog(_task(colour="red")))


# ---- reminder and escalation rules (structured follow_up) ------------------


def test_standard_escalation_matches_rule_02(catalog):
    ladder = catalog.rules.escalation
    assert ladder.on_due == ("owner",)
    assert ladder.one_day_late == ("owner", "pratishtha")
    assert ladder.two_days_late == ("pratishtha", "shweta")
    assert catalog.rules.serious_problem_to == ("shweta", "niranjan")


def test_rule_04_is_on_for_pre_joining_tasks(catalog):
    # HR (2026-12-15): "twice as fast" is about the pre-joining checklist items.
    rule = catalog.rules.last_days_before_joining
    assert (rule.enabled, rule.days_before_doj, rule.stages) == (True, 3, (1, 2))


def _rules(catalog, code):
    return [
        (f.trigger, getattr(f, f.trigger), f.to, f.severity.value)
        for f in catalog.get(code).follow_up
    ]


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("ONB-001", [("on_outcome", "detail_missing", ("recruiter",), "normal")]),
        ("ONB-002", [("days_after_sent", (1, 2), ("new_joiner",), "normal")]),
        ("ONB-003", [("on_outcome", "concern_found", ("shweta", "niranjan"), "serious")]),
        ("ONB-007", [("days_before_doj", (5, 3), ("manager", "mentor", "domain_owner"), "normal")]),
        ("ONB-009", [("every_days", 2, ("new_joiner",), "normal")]),
        ("ONB-010", [("every_days", 3, ("new_joiner",), "normal")]),
        ("ONB-015", [("on_due", True, ("pratishtha", "shweta"), "urgent")]),
        (
            "ONB-017",
            [
                ("on_outcome", "no", ("partap",), "urgent"),
                ("on_outcome", "no", ("shweta", "niranjan"), "serious"),
            ],
        ),
        ("ONB-020", [("on_outcome", "mismatch", ("shweta", "niranjan"), "serious")]),
        ("ONB-053", [("on_outcome", "no", ("shweta", "domain_owner"), "urgent")]),
        ("ONB-061", [("on_outcome", "unhappy", ("pratishtha",), "urgent")]),
    ],
)
def test_follow_ups_match_tracker(catalog, code, expected):
    assert _rules(catalog, code) == expected


def test_laptop_two_hours_late_waits_120_minutes(catalog):
    late = catalog.get("ONB-017").follow_up[1]
    assert (late.after_minutes, late.basis) == (120, "assumed")


def test_sessions_get_a_reminder_before(catalog):
    sessions = [
        t.code for t in catalog.active if any(f.minutes_before_session for f in t.follow_up)
    ]
    assert sessions == [
        "ONB-030",
        "ONB-031",
        "ONB-032",
        "ONB-033",
        "ONB-034",
        "ONB-041",
        "ONB-042",
        "ONB-043",
    ]


def test_every_custom_rule_is_machine_readable(catalog):
    """Each task whose tracker text describes more than RULE-02 says how it runs."""
    by_timing = {"ONB-016", "ONB-038", "ONB-035"}  # sent at a fixed time or day
    for t in catalog.active:
        if not t.reminders or t.reminders.startswith("Standard"):
            continue
        assert t.follow_up or t.book_first or t.batch or t.code in by_timing, t.code
    assert catalog.get("ONB-018").book_first
    assert catalog.get("ONB-055").batch == "month_joiners"


def test_serious_problems_reach_rule_03_people(catalog):
    for t in catalog.active:
        if t.serious_problem:
            serious = [f for f in t.follow_up if f.severity == "serious"]
            assert serious and set(serious[0].to) == set(catalog.rules.serious_problem_to)


@pytest.mark.parametrize(
    ("follow_up", "error"),
    [
        ({}, "exactly one trigger"),
        ({"every_days": 2, "on_due": True}, "exactly one trigger"),
        ({"days_after_sent": []}, "non-empty"),
        ({"on_due": True, "after_minutes": 5}, "after_minutes"),
        ({"on_due": True, "to": ["ceo"]}, "unknown follow_up recipients"),
        ({"on_outcome": "maybe"}, "not one of outcomes"),
        ({"on_due": True, "severity": "serious"}, "must name"),
    ],
)
def test_rejects_bad_follow_up(follow_up, error):
    bad = _task(outcomes=["yes", "no"], follow_up=[follow_up])
    with pytest.raises(ValidationError, match=error):
        Catalog.model_validate(_catalog(bad))


def test_rejects_days_before_doj_on_offer_task():
    bad = _task(
        timing={"anchor": "offer_accepted", "offset_days": 0, "basis": "pdf", "text": "x"},
        follow_up=[{"days_before_doj": [3]}],
    )
    with pytest.raises(ValidationError, match="joining date"):
        Catalog.model_validate(_catalog(bad))


def test_serious_problem_needs_serious_follow_up():
    with pytest.raises(ValidationError, match="serious follow_up"):
        Catalog.model_validate(_catalog(_task(serious_problem="x")))
