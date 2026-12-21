"""What the API accepts for a joiner. Unknown fields are rejected."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from ..db import JoinerStatus
from ..engine import TaskStatus, WorkMode

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, to_lower=True, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
    ),
]


ChatUser = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^users/[0-9]+$")]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class JoinerCreate(_Strict):
    name: Text
    personal_email: Email
    work_email: Email | None = None
    emp_code: Text | None = None
    designation: Text | None = None
    department: Text | None = None
    offer_accepted_on: date
    doj: date
    work_mode: WorkMode
    is_vts: bool = False
    is_fresher: bool = False
    is_senior: bool | None = None  # leave empty until Pratishtha answers (ONB-037)
    is_finance_hr: bool = False
    laptop_type: Text | None = None
    seat: Text | None = None
    delivery_address: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
        | None
    ) = None
    birth_date: date | None = None
    chat_user_id: ChatUser | None = None  # users/<id>; set by the Admin console step
    pilot: bool = False
    # Who looks after this joiner: ids from /api/people (null = not assigned yet).
    manager_id: int | None = None
    mentor_id: int | None = None
    domain_owner_id: int | None = None
    recruiter_id: int | None = None
    hr_buddy_id: int | None = None
    work_buddy_id: int | None = None
    tracked_from: date | None = Field(
        default=None,
        description=(
            "The day the agent takes the joiner on; steps due before it are left to HR "
            "(one list to Pratishtha, no reminders). The API and the sheet sync default "
            "it to the day the joiner is added."
        ),
    )


# Fields that may not be cleared with null (the database needs a value).
REQUIRED_ON_UPDATE = frozenset(
    {
        "name",
        "personal_email",
        "offer_accepted_on",
        "doj",
        "work_mode",
        "is_vts",
        "is_fresher",
        "is_finance_hr",
        "pilot",
        "status",
    }
)


class JoinerUpdate(_Strict):
    """Send only the fields that change. `is_senior: null` means "not answered"."""

    name: Text | None = None
    personal_email: Email | None = None
    work_email: Email | None = None
    emp_code: Text | None = None
    designation: Text | None = None
    department: Text | None = None
    offer_accepted_on: date | None = None
    doj: date | None = None
    work_mode: WorkMode | None = None
    is_vts: bool | None = None
    is_fresher: bool | None = None
    is_senior: bool | None = None
    is_finance_hr: bool | None = None
    laptop_type: Text | None = None
    seat: Text | None = None
    delivery_address: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
        | None
    ) = None
    birth_date: date | None = None
    chat_user_id: ChatUser | None = None
    pilot: bool | None = None
    status: JoinerStatus | None = None
    # Who looks after this joiner: ids from /api/people (null = not assigned yet).
    manager_id: int | None = None
    mentor_id: int | None = None
    domain_owner_id: int | None = None
    recruiter_id: int | None = None
    hr_buddy_id: int | None = None
    work_buddy_id: int | None = None
    # Move it earlier to let the agent do and chase older steps; null = the whole plan.
    tracked_from: date | None = None

    @model_validator(mode="after")
    def _required_not_null(self) -> JoinerUpdate:
        bad = sorted(
            k for k in self.model_fields_set & REQUIRED_ON_UPDATE if getattr(self, k) is None
        )
        if bad:
            raise ValueError(f"cannot be null: {', '.join(bad)}")
        return self


class TaskStatusUpdate(_Strict):
    status: TaskStatus
    completed_on: date | None = Field(
        default=None, description="Only with status 'completed'; defaults to today (IST)."
    )


class TaskOutcomeUpdate(_Strict):
    outcome: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class BackgroundCheckResult(_Strict):
    """Ongrid's result for ONB-003 (entered by HR until Ongrid is connected)."""

    report_file_id: Annotated[
        str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9_-]{10,200}$")
    ] = Field(description="Google Drive file id of the report")
    summary: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ] = Field(description="Short summary of the result and any concerns")
    concerns: bool = Field(False, description="True alerts Shweta and Niranjan at once")


class TaskSessionUpdate(_Strict):
    starts_at: datetime | None = Field(
        description="Start with a time zone, e.g. 2027-01-04T11:00:00+05:30; null clears it."
    )
