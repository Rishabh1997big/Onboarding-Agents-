"""Pydantic models for config/tasks.yaml.

The catalog is validated at startup, so a typo in the YAML fails loudly
instead of silently at 9:30 AM on a joiner's first day.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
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


class ActionKind(StrEnum):
    """What the agent itself does for a task (see `actions` in tasks.yaml)."""

    MESSAGE = "message"  # send a template to people
    QUESTION = "question"  # a message with answer buttons (the task's outcomes)
    DRAFT = "draft"  # approvers approve a draft; then it goes out (and may need signing)
    COLLECT = "collect"  # ask HR for joiner details; done when they are filled in
    CALENDAR = "calendar"  # invite once a session time is known (asks the owner for one)
    CHAT_POST = "chat_post"  # post an approved draft in a Chat space
    CHAT_SPACES = "chat_spaces"  # add the joiner to company Chat spaces
    CHAT_SPACE = "chat_space"  # create a Chat space with the joiner
    SHEET_ROW = "sheet_row"  # add the joiner's row to a Google Sheet
    DIRECTORY = "directory"  # update title, department and manager in the Admin console
    DRIVE_SAVE = "drive_save"  # save a file in a Drive folder under a standard name
    HRMS = "hrms"  # a write to the HRMS internal API (`op` says which)


class HrmsOp(StrEnum):
    """What an `hrms` action asks the HRMS to do (clients/hrms.py)."""

    CREATE_EMPLOYEE = "create_employee"  # ONB-052: the joiner's HRMS account
    OPEN_GOALS = "open_goals"  # ONB-054: a goal sheet (KRA, KPI, Balanced Scorecard)
    OPEN_PROBATION_REVIEW = "open_probation_review"  # ONB-062: the probation review


class DoneWhen(StrEnum):
    """When the agent marks the task done."""

    SENT = "sent"  # its actions are queued
    ANSWER = "answer"  # it got one of done_outcomes
    DONE = "done"  # a person presses Done (Chat) or HR marks it
    FIELDS = "fields"  # the collect action's joiner fields are filled in
    APPROVED = "approved"  # the draft is approved
    SIGNED = "signed"  # the approved document is signed (the signer presses Signed)


# Joiner details an action may need (collect) or read; see db.models.Joiner.
JOINER_FIELDS = frozenset(
    {
        "manager_id",
        "mentor_id",
        "domain_owner_id",
        "recruiter_id",
        "hr_buddy_id",
        "work_buddy_id",
        "laptop_type",
        "seat",
        "delivery_address",
        "work_email",
        "emp_code",
        "designation",
        "department",
        "birth_date",
        "chat_user_id",
    }
)
SHEETS = frozenset({"resource_management", "anniversary", "birthday", "order"})
SPACES = frozenset(
    {
        "team_official",
        "cheer_up_souls",
        "ai_updates",
        "recognitions",
        "celebration",
        "vts_team",
        "office_crew",
    }
)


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


class SpaceRef(_Strict):
    key: str
    only: AppliesTo | None = None  # vts / wfo: only for those joiners

    @field_validator("key")
    @classmethod
    def _known(cls, v: str) -> str:
        if v not in SPACES:
            raise ValueError(f"unknown space {v!r}; known: {sorted(SPACES)}")
        return v


class Action(_Strict):
    """One thing the agent does for a task. Text comes from config/messages.yaml
    (key `template`, default the task code); a {placeholder} with no value makes
    the action wait and report what is missing instead of sending."""

    kind: ActionKind
    template: str | None = None
    to: tuple[str, ...] = ()  # roles; default: the people in the task's `to`
    cc: tuple[str, ...] = ()  # default: the task's `cc`
    lead_days: int = Field(default=0, ge=0)  # act this many days before the due date
    doj_offset: int | None = None  # undated task: act on the joining date + this many days
    answers: tuple[str, ...] = ()  # question: the buttons; default: the task's outcomes
    ignore_deps: bool = False  # run even while depends_on tasks are open (timed steps always)
    skip_if_done: str | None = None  # not needed (task done) once this other task is done
    needs: tuple[str, ...] = ()  # extra values that must be known (e.g. birth_date)
    fields: tuple[str, ...] = ()  # collect: joiner fields HR fills in
    sign: bool = False  # draft: the recipient signs after approval
    on_approve_set: dict[str, bool] = Field(default_factory=dict)  # draft: joiner flags
    on_reject_set: dict[str, bool] = Field(default_factory=dict)
    sheet: str | None = None  # sheet_row
    space: str | None = None  # chat_post
    from_draft: str | None = None  # chat_post: the task whose approved draft is posted
    spaces: tuple[SpaceRef, ...] = ()  # chat_spaces
    source: str | None = None  # drive_save: the task whose data holds the file
    op: HrmsOp | None = None  # hrms
    attendees: tuple[str, ...] = ()  # calendar; default: the task's `to`
    duration_minutes: int = Field(default=60, ge=5)
    default_time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    # One for the group, not one per joiner. calendar: one session for every joiner
    # waiting for it (one request to the host, one time, one meeting). draft: one
    # draft and approval for everyone joining the same day. chat_post: one post per
    # approved draft (a group's draft is posted once).
    shared: bool = False
    notify: tuple[str, ...] = ()  # chat_post: people told once it is up (add the photo)
    basis: Basis = Basis.PDF
    note: str | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        k = self.kind
        for name, roles in (("to", self.to), ("cc", self.cc), ("attendees", self.attendees)):
            unknown = set(roles) - PERSON_ROLES
            if unknown:
                raise ValueError(f"unknown action {name}: {sorted(unknown)}")
        bad = set(self.fields) - JOINER_FIELDS
        if bad:
            raise ValueError(f"unknown joiner fields: {sorted(bad)}")
        if (k == ActionKind.COLLECT) != bool(self.fields):
            raise ValueError("fields is required for, and only for, collect")
        if (k == ActionKind.SHEET_ROW) != (self.sheet is not None):
            raise ValueError("sheet is required for, and only for, sheet_row")
        if self.sheet is not None and self.sheet not in SHEETS:
            raise ValueError(f"unknown sheet {self.sheet!r}; known: {sorted(SHEETS)}")
        if (k == ActionKind.CHAT_POST) != (self.space is not None and self.from_draft is not None):
            raise ValueError("chat_post needs space and from_draft (and only it has them)")
        if self.space is not None and self.space not in SPACES:
            raise ValueError(f"unknown space {self.space!r}")
        if (k == ActionKind.CHAT_SPACES) != bool(self.spaces):
            raise ValueError("spaces is required for, and only for, chat_spaces")
        if (k == ActionKind.DRIVE_SAVE) != (self.source is not None):
            raise ValueError("source is required for, and only for, drive_save")
        if (k == ActionKind.HRMS) != (self.op is not None):
            raise ValueError("op is required for, and only for, hrms")
        if (self.sign or self.on_approve_set or self.on_reject_set) and k != ActionKind.DRAFT:
            raise ValueError("sign / on_approve_set / on_reject_set only go with draft")
        for flags in (self.on_approve_set, self.on_reject_set):
            if set(flags) - {"is_senior"}:
                raise ValueError("only is_senior can be set from an approval")
        if self.default_time is not None and k != ActionKind.CALENDAR:
            raise ValueError("default_time only goes with calendar")
        if self.shared and k not in (ActionKind.CALENDAR, ActionKind.DRAFT, ActionKind.CHAT_POST):
            raise ValueError("shared only goes with calendar, draft or chat_post")
        if self.notify and k != ActionKind.CHAT_POST:
            raise ValueError("notify only goes with chat_post")
        if set(self.notify) - PERSON_ROLES:
            raise ValueError(f"unknown action notify: {sorted(set(self.notify) - PERSON_ROLES)}")
        return self


class Ladder(_Strict):
    """RULE-02, the standard escalation for every dated task that is not done."""

    on_due: tuple[str, ...]  # "owner" = the task's owner
    one_day_late: tuple[str, ...]
    two_days_late: tuple[str, ...]


class LastDaysRule(_Strict):
    """RULE-04: in the last days before joining, pre-joining items move twice as fast.

    HR (2026-12-15): it is about the pre-joining checklist, i.e. the tasks of
    ``stages``. Their repeating reminders (``every_days``) come twice as often.
    ``days_before_doj`` counts working days, so a Monday joiner's window is
    Wednesday to Friday, not a weekend (decided 2026-12-15).
    """

    enabled: bool
    days_before_doj: int = Field(ge=1)
    stages: tuple[int, ...] = (1, 2)
    note: str

    def applies(self, task_stage: int, today: date, doj: date, cal) -> bool:
        """Is ``today`` one of the last ``days_before_doj`` working days before ``doj``?"""
        if not self.enabled or task_stage not in self.stages or today >= doj:
            return False
        start = doj
        for _ in range(self.days_before_doj):
            start = cal.on_or_before(start - timedelta(days=1))
        return today >= start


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
    actions: tuple[Action, ...] = ()  # what the agent does; empty = reminders only
    done_when: DoneWhen | None = None  # default from the first action's kind
    done_outcomes: tuple[str, ...] = ()  # done_when answer: these answers finish it
    placeholder: bool = False
    notes: str | None = None

    @property
    def needs_approval(self) -> bool:
        return bool(self.approver)

    @property
    def finish(self) -> DoneWhen | None:
        """When the agent marks it done: done_when, else from the first action."""
        if self.done_when is not None or not self.actions:
            return self.done_when
        return {
            ActionKind.QUESTION: DoneWhen.ANSWER,
            ActionKind.DRAFT: DoneWhen.SIGNED if self.actions[0].sign else DoneWhen.APPROVED,
            ActionKind.COLLECT: DoneWhen.FIELDS,
        }.get(self.actions[0].kind, DoneWhen.SENT)

    @property
    def shared_session(self) -> Action | None:
        """Its calendar action, when that is one group session for many joiners."""
        return next((a for a in self.actions if a.kind == ActionKind.CALENDAR and a.shared), None)

    @property
    def grouped(self) -> bool:
        """Done once for a group of joiners (a shared action): staff are reminded once."""
        return any(a.shared for a in self.actions)

    @property
    def finishing_outcomes(self) -> tuple[str, ...]:
        return self.done_outcomes or self.outcomes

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
        dated = self.timing.anchor in (Anchor.OFFER_ACCEPTED, Anchor.DOJ, Anchor.DAY_OF_MONTH)
        for a in self.actions:
            if a.kind == ActionKind.QUESTION and not self.outcomes:
                raise ValueError("a question action needs the task's outcomes")
            if set(a.answers) - set(self.outcomes):
                raise ValueError("action answers must be among the task's outcomes")
            if a.doj_offset is not None and dated:
                raise ValueError("doj_offset is only for tasks without a due date")
            if a.lead_days and not dated:
                raise ValueError("lead_days needs a task with a due date")
            if a.kind == ActionKind.DRAFT and not self.approver:
                raise ValueError("a draft action needs the task's approver")
            if self.code in (a.from_draft, a.source, a.skip_if_done):
                raise ValueError("from_draft / source / skip_if_done must name another task")
        if set(self.done_outcomes) - set(self.outcomes):
            raise ValueError("done_outcomes must be among outcomes")
        if self.done_when is not None and not self.actions:
            raise ValueError("done_when needs actions")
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
            for act in t.actions:
                for ref in (act.from_draft, act.source, act.skip_if_done):
                    if ref is not None and ref not in known:
                        raise ValueError(f"{t.code} action refers to unknown task {ref}")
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
