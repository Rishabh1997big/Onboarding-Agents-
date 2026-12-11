"""Pydantic models for config/tasks.yaml.

The catalog is validated at startup, so a typo in the YAML fails loudly
instead of silently at 9:30 AM on a joiner's first day.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# People: roles resolved per joiner (manager, buddies...) or fixed staff (from .env).
PERSON_ROLES = frozenset(
    {
        # per joiner
        "new_joiner",
        "manager",
        "mentor",
        "domain_owner",
        "recruiter",
        "hr_buddy",
        "work_buddy",
        "month_joiners",
        "senior_manager",
        # fixed staff
        "pratishtha",
        "shweta",
        "niranjan",
        "vidit",
        "akash",
        "partap",
        "apurva",
        "balram",
        "pradeep",
        "abhishek_tanwar",
        "nitish",
        "payroll",
        "hr_team",
        # the agent itself
        "hr_ai_agent",
    }
)

# Systems the agent writes to instead of a person.
SYSTEM_TARGETS = frozenset(
    {
        "resource_management_sheet",
        "anniversary_sheet",
        "birthday_sheet",
        "order_sheet",
        "admin_console",
        "chat_space_team_official",
        "company_chat_spaces",
        "hr_assistant_account",
        "background_check_folder",
        "identity_photos_folder",
    }
)

TARGETS = PERSON_ROLES | SYSTEM_TARGETS
CODE_RE = re.compile(r"^ONB-\d{3}$")


class Execution(StrEnum):
    AGENT_DOES_IT = "agent_does_it"
    AGENT_PREPARES = "agent_prepares_person_approves"
    PERSON_DOES = "person_does_agent_reminds"
    PERSON_DECIDES = "person_decides"
    TBC = "tbc"


class AppliesTo(StrEnum):
    ALL = "all"
    VTS = "vts"
    WFO = "wfo"
    FRESHER = "fresher"
    SENIOR = "senior"
    FINANCE_HR = "finance_hr"
    TBC = "tbc"


class Priority(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Anchor(StrEnum):
    OFFER_ACCEPTED = "offer_accepted"
    DOJ = "doj"
    EVENT = "event"
    MONTHLY = "monthly"
    DAY_OF_MONTH = "day_of_month"
    TBC = "tbc"


class Basis(StrEnum):
    PDF = "pdf"
    ASSUMED = "assumed"
    EVENT_DRIVEN = "event_driven"
    NOT_IN_PDF = "not_in_pdf"


class Severity(StrEnum):
    NORMAL = "normal"  # a reminder
    URGENT = "urgent"  # e.g. the laptop has not arrived on day one
    SERIOUS = "serious"  # RULE-03: goes out at once, also in quiet hours once HR agrees


class Batch(StrEnum):
    MONTH_JOINERS = "month_joiners"  # one shared invite for all joiners of the month


class ReadinessItem(StrEnum):
    LAPTOP_DISPATCHED = "laptop_dispatched"
    EMAIL_FORMS_DOCUMENTS = "email_forms_documents"
    LAPTOP_AGREEMENT = "laptop_agreement"
    TRAINING_PLAN = "training_plan"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Timing(_Strict):
    anchor: Anchor
    offset_days: int | None = None
    day: int | None = Field(default=None, ge=1, le=31)
    time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    basis: Basis
    text: str

    @model_validator(mode="after")
    def _check_anchor_fields(self) -> Self:
        dated = self.anchor in (Anchor.OFFER_ACCEPTED, Anchor.DOJ)
        if dated and self.offset_days is None:
            raise ValueError(f"anchor {self.anchor} needs offset_days")
        if not dated and self.offset_days is not None:
            raise ValueError(f"anchor {self.anchor} must not have offset_days")
        if (self.anchor == Anchor.DAY_OF_MONTH) != (self.day is not None):
            raise ValueError("day is required for, and only for, anchor day_of_month")
        return self


TRIGGERS = (
    "days_after_sent",
    "days_before_doj",
    "on_due",
    "every_days",
    "minutes_before_session",
    "on_outcome",
)


class FollowUp(_Strict):
    """One machine-readable reminder or alert, on top of the standard escalation.

    Exactly one trigger:
      days_after_sent         [1, 2]  N calendar days after the agent's first message
      days_before_doj         [5, 3]  N calendar days before the joining date
      on_due                  true    on the due date, if the task is not done
      every_days              2       repeat every N days after the first message, until done
      minutes_before_session  60      before the calendar session the task books
      on_outcome              "no"    when the task's answer is this outcome; with
                                      after_minutes, only if still unresolved by then
    A day on a weekend or holiday moves to the next working day; days_before_doj
    moves to the working day before, like due dates.
    """

    days_after_sent: tuple[int, ...] | None = None
    days_before_doj: tuple[int, ...] | None = None
    on_due: bool | None = None
    every_days: int | None = Field(default=None, ge=1)
    minutes_before_session: int | None = Field(default=None, ge=1)
    on_outcome: str | None = None
    after_minutes: int | None = Field(default=None, ge=1)

    to: tuple[str, ...] = ()  # empty = the task's people in `to`
    severity: Severity = Severity.NORMAL
    basis: Basis = Basis.PDF
    note: str | None = None

    @property
    def trigger(self) -> str:
        return next(n for n in TRIGGERS if getattr(self, n) not in (None, False))

    @model_validator(mode="after")
    def _check(self) -> Self:
        set_ = [n for n in TRIGGERS if getattr(self, n) not in (None, False)]
        if len(set_) != 1:
            raise ValueError(f"a follow_up needs exactly one trigger, got {set_ or 'none'}")
        for days in (self.days_after_sent, self.days_before_doj):
            if days is not None and (not days or min(days) < 1):
                raise ValueError("day lists must be non-empty and positive")
        if self.after_minutes is not None and self.on_outcome is None:
            raise ValueError("after_minutes only goes with on_outcome")
        unknown = set(self.to) - PERSON_ROLES
        if unknown:
            raise ValueError(f"unknown follow_up recipients: {sorted(unknown)}")
        if self.severity == Severity.SERIOUS and not self.to:
            raise ValueError("a serious follow_up must name its recipients")
        return self


class Ladder(_Strict):
    """RULE-02, the standard escalation for every dated task that is not done."""

    on_due: tuple[str, ...]  # "owner" = the task's owner
    one_day_late: tuple[str, ...]
    two_days_late: tuple[str, ...]


class LastDaysRule(_Strict):
    """RULE-04: 'everything moves twice as fast' before joining (Open Questions #9)."""

    enabled: bool
    days_before_doj: int = Field(ge=1)
    note: str


class Rules(_Strict):
    escalation: Ladder
    serious_problem_to: tuple[str, ...]  # RULE-03
    last_days_before_joining: LastDaysRule

    @model_validator(mode="after")
    def _check_roles(self) -> Self:
        allowed = PERSON_ROLES | {"owner"}
        for name in ("on_due", "one_day_late", "two_days_late"):
            unknown = set(getattr(self.escalation, name)) - allowed
            if unknown:
                raise ValueError(f"unknown escalation recipients: {sorted(unknown)}")
        unknown = set(self.serious_problem_to) - PERSON_ROLES
        if unknown:
            raise ValueError(f"unknown serious_problem_to: {sorted(unknown)}")
        return self


class Task(_Strict):
    code: str = Field(pattern=CODE_RE.pattern)
    name: str
    stage: int = Field(ge=0, le=4)
    execution: Execution
    owner: str
    approver: tuple[str, ...] = ()
    approval_question: str | None = None
    applies_to: AppliesTo
    priority: Priority
    depends_on: tuple[str, ...] = ()
    timing: Timing
    to: tuple[str, ...] = ()
    cc: tuple[str, ...] = ()
    agent_action: str
    reminders: str | None = None  # the tracker's text, for people; follow_up is what runs
    follow_up: tuple[FollowUp, ...] = ()
    outcomes: tuple[str, ...] = ()  # answers the task can get, e.g. [yes, no]
    book_first: bool = False  # book before any other day-one session (ONB-018)
    batch: Batch | None = None
    serious_problem: str | None = None
    readiness_item: ReadinessItem | None = None
    placeholder: bool = False
    notes: str | None = None

    @property
    def needs_approval(self) -> bool:
        return bool(self.approver)

    @field_validator("depends_on")
    @classmethod
    def _check_dep_codes(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        for code in v:
            if not CODE_RE.match(code):
                raise ValueError(f"bad task code in depends_on: {code}")
        return v

    @model_validator(mode="after")
    def _check_roles(self) -> Self:
        if self.placeholder:
            if self.stage != 0 or self.owner != "tbc":
                raise ValueError("placeholders must have stage 0 and owner tbc")
            return self

        if self.stage == 0:
            raise ValueError("stage 0 is only for placeholders")
        if self.execution == Execution.TBC or self.applies_to == AppliesTo.TBC:
            raise ValueError("tbc values are only for placeholders")
        if self.owner not in PERSON_ROLES:
            raise ValueError(f"unknown owner role: {self.owner}")
        for field, values, allowed in (
            ("approver", self.approver, PERSON_ROLES),
            ("to", self.to, TARGETS),
            ("cc", self.cc, PERSON_ROLES),
        ):
            unknown = set(values) - allowed
            if unknown:
                raise ValueError(f"unknown {field}: {sorted(unknown)}")
        if not self.to:
            raise ValueError("a real task needs at least one recipient in `to`")
        for f in self.follow_up:
            if f.on_outcome is not None and f.on_outcome not in self.outcomes:
                raise ValueError(f"on_outcome {f.on_outcome!r} is not one of outcomes")
            if f.days_before_doj is not None and self.timing.anchor != Anchor.DOJ:
                raise ValueError("days_before_doj needs a task timed from the joining date")
        if self.serious_problem and not any(f.severity == Severity.SERIOUS for f in self.follow_up):
            raise ValueError("a serious_problem task needs a serious follow_up")
        if self.execution == Execution.PERSON_DECIDES and not self.approver:
            raise ValueError("person_decides tasks need an approver")
        if self.execution == Execution.AGENT_PREPARES and not self.approver:
            raise ValueError("agent_prepares tasks need an approver")
        if self.code in self.depends_on:
            raise ValueError("a task cannot depend on itself")
        return self


class Catalog(_Strict):
    version: int
    rules: Rules
    tasks: tuple[Task, ...]

    @model_validator(mode="after")
    def _check_catalog(self) -> Self:
        codes = [t.code for t in self.tasks]
        dupes = {c for c in codes if codes.count(c) > 1}
        if dupes:
            raise ValueError(f"duplicate task codes: {sorted(dupes)}")
        known = set(codes)
        for t in self.tasks:
            missing = set(t.depends_on) - known
            if missing:
                raise ValueError(f"{t.code} depends on unknown tasks: {sorted(missing)}")
        self._check_no_cycles()
        return self

    def _check_no_cycles(self) -> None:
        graph = {t.code: t.depends_on for t in self.tasks}
        state: dict[str, int] = {}  # 1 = visiting, 2 = done

        def visit(code: str, path: list[str]) -> None:
            if state.get(code) == 2:
                return
            if state.get(code) == 1:
                raise ValueError(f"dependency cycle: {' -> '.join([*path, code])}")
            state[code] = 1
            for dep in graph[code]:
                visit(dep, [*path, code])
            state[code] = 2

        for code in graph:
            visit(code, [])

    @property
    def active(self) -> tuple[Task, ...]:
        """Tasks that can be scheduled (placeholders excluded)."""
        return tuple(t for t in self.tasks if not t.placeholder)

    def get(self, code: str) -> Task:
        for t in self.tasks:
            if t.code == code:
                return t
        raise KeyError(code)
