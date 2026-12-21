"""Database tables (docs/ARCHITECTURE.md section 3). Change them only through Alembic.

Enums are stored as text with a CHECK constraint, not as native PostgreSQL enums,
so adding a value later is a one-line migration.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from ..engine import TaskStatus, WorkMode

# Stable constraint names, so migrations can refer to them.
NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


def _enum(cls: type[StrEnum], name: str) -> Enum:
    return Enum(
        cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=32,
        values_callable=lambda e: [m.value for m in e],
        validate_strings=True,
    )


def _now() -> Any:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class JoinerStatus(StrEnum):
    ACTIVE = "active"  # onboarding in progress
    COMPLETED = "completed"  # all applicable tasks done
    WITHDRAWN = "withdrawn"  # offer withdrawn or joiner did not join: no more messages


class Person(Base):
    """Staff the agent talks to: HR, managers, mentors, buddies, IT, Admin, Finance."""

    __tablename__ = "people"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    email: Mapped[str] = mapped_column(Text, unique=True)
    chat_user_id: Mapped[str | None] = mapped_column(Text, unique=True)
    phone: Mapped[str | None] = mapped_column(Text)  # shared with joiners (buddy intro)
    roles: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    created_at: Mapped[datetime] = _now()


class Joiner(Base):
    __tablename__ = "joiners"
    __table_args__ = (
        # One active onboarding per person; a withdrawn record does not block a re-offer.
        Index(
            "uq_joiners_personal_email_active",
            text("lower(personal_email)"),
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        CheckConstraint("offer_accepted_on <= doj", name="offer_before_doj"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    personal_email: Mapped[str] = mapped_column(Text)
    work_email: Mapped[str | None] = mapped_column(Text)
    emp_code: Mapped[str | None] = mapped_column(Text, unique=True)
    designation: Mapped[str | None] = mapped_column(Text)
    department: Mapped[str | None] = mapped_column(Text)

    offer_accepted_on: Mapped[date] = mapped_column(Date)
    doj: Mapped[date] = mapped_column(Date)
    work_mode: Mapped[WorkMode] = mapped_column(_enum(WorkMode, "work_mode"))
    is_vts: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    is_fresher: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    is_senior: Mapped[bool | None] = mapped_column(Boolean)  # NULL = not answered yet
    is_finance_hr: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))

    manager_id: Mapped[int | None] = mapped_column(ForeignKey("people.id"))
    mentor_id: Mapped[int | None] = mapped_column(ForeignKey("people.id"))
    domain_owner_id: Mapped[int | None] = mapped_column(ForeignKey("people.id"))
    recruiter_id: Mapped[int | None] = mapped_column(ForeignKey("people.id"))
    hr_buddy_id: Mapped[int | None] = mapped_column(ForeignKey("people.id"))
    work_buddy_id: Mapped[int | None] = mapped_column(ForeignKey("people.id"))

    laptop_type: Mapped[str | None] = mapped_column(Text)
    seat: Mapped[str | None] = mapped_column(Text)
    delivery_address: Mapped[str | None] = mapped_column(Text)  # laptop and welcome kit
    birth_date: Mapped[date | None] = mapped_column(Date)  # birthday sheet (ONB-036)
    # users/<id> once the joiner has a Workspace account; then they get Chat with buttons
    chat_user_id: Mapped[str | None] = mapped_column(Text, unique=True)
    pilot: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # The day the agent took the joiner on: by default the day they were added. Steps
    # due before it are left to HR (one list, no reminders); NULL = the whole plan.
    tracked_from: Mapped[date | None] = mapped_column(Date)
    status: Mapped[JoinerStatus] = mapped_column(
        _enum(JoinerStatus, "joiner_status"), server_default=JoinerStatus.ACTIVE.value
    )
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    tasks: Mapped[list[TaskInstance]] = relationship(
        back_populates="joiner", order_by="TaskInstance.task_code"
    )


class TaskInstance(Base):
    """One catalog task for one joiner. Created for every named task, applicable or not,
    so a later profile change (e.g. the senior answer) only flips `applicable`."""

    __tablename__ = "task_instances"
    __table_args__ = (
        UniqueConstraint("joiner_id", "task_code", name="uq_task_instances_joiner_task"),
        Index(
            "ix_task_instances_open_due", "due_on", postgresql_where=text("status <> 'completed'")
        ),
        CheckConstraint(
            "(status = 'completed') = (completed_on IS NOT NULL)", name="completed_has_date"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    joiner_id: Mapped[int] = mapped_column(ForeignKey("joiners.id", ondelete="CASCADE"))
    task_code: Mapped[str] = mapped_column(Text)
    catalog_version: Mapped[str] = mapped_column(Text)
    applicable: Mapped[bool] = mapped_column(Boolean)
    due_on: Mapped[date | None] = mapped_column(Date)  # NULL = no fixed date
    status: Mapped[TaskStatus] = mapped_column(
        _enum(TaskStatus, "task_status"), server_default=TaskStatus.NOT_STARTED.value
    )
    completed_on: Mapped[date | None] = mapped_column(Date)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_by: Mapped[str | None] = mapped_column(Text)
    approval_status: Mapped[str | None] = mapped_column(Text)  # used from step 3
    # The answer the task got (one of the catalog task's `outcomes`), and when.
    outcome: Mapped[str | None] = mapped_column(Text)
    outcome_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Start of the calendar session the task books; session reminders count back from it.
    session_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # What a task carries for later steps, e.g. the background-check report file id.
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    joiner: Mapped[Joiner] = relationship(back_populates="tasks")


class Approval(Base):
    __tablename__ = "approvals"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    task_instance_id: Mapped[int] = mapped_column(ForeignKey("task_instances.id"))
    approver_id: Mapped[int | None] = mapped_column(ForeignKey("people.id"))
    kind: Mapped[str] = mapped_column(Text)  # draft | decision
    draft: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    card_message_id: Mapped[str | None] = mapped_column(Text)
    decision: Mapped[str | None] = mapped_column(Text)
    decided_by: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now()


class OutboxStatus(StrEnum):
    PENDING = "pending"  # waiting for its send_after time or a retry
    SENDING = "sending"  # handed to Gmail/Chat; if a run dies here we never resend blindly
    SENT = "sent"
    SHADOWED = "shadowed"  # shadow mode: logged, not sent
    SKIPPED = "skipped"  # sending is on but the joiner is not in the pilot
    CANCELLED = "cancelled"  # the joiner is no longer active
    FAILED = "failed"  # out of retries, or interrupted mid-send: HR must look


OUTBOX_DONE = frozenset(
    {
        OutboxStatus.SENT,
        OutboxStatus.SHADOWED,
        OutboxStatus.SKIPPED,
        OutboxStatus.CANCELLED,
        OutboxStatus.FAILED,
    }
)


class Channel(StrEnum):
    EMAIL = "email"
    CHAT = "chat"  # a DM with a person (users/...) or a post in a space (spaces/...)
    CALENDAR = "calendar"  # an invite
    # Writes to Google systems go through the outbox too: once-only, shadow mode, retries.
    CHAT_MEMBER = "chat_member"  # add someone to a Chat space
    CHAT_SPACE = "chat_space"  # create a Chat space
    SHEET = "sheet"  # add a row to a Google Sheet
    DIRECTORY = "directory"  # update a user in the Admin console
    DRIVE = "drive"  # save a file in a Drive folder
    HRMS = "hrms"  # a write to the HRMS internal API (clients/hrms.py)


class Audience(StrEnum):
    JOINER = "joiner"  # RULE-01 applies: quiet hours, daily cap, pilot allowlist
    STAFF = "staff"  # HR, manager, buddies, IT...


class Outbox(Base):
    __tablename__ = "outbox"
    __table_args__ = (
        Index("ix_outbox_pending", "send_after", postgresql_where=text("status = 'pending'")),
        Index("ix_outbox_joiner_sent", "joiner_id", "sent_at"),  # daily cap count
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(Text, unique=True)
    joiner_id: Mapped[int | None] = mapped_column(ForeignKey("joiners.id"))
    task_instance_id: Mapped[int | None] = mapped_column(ForeignKey("task_instances.id"))
    channel: Mapped[Channel] = mapped_column(_enum(Channel, "outbox_channel"))
    audience: Mapped[Audience] = mapped_column(_enum(Audience, "outbox_audience"))
    recipient: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # A fixed-time day-one step (10:00 welcome ...). Skips quiet hours and the daily
    # cap only while fixed_time_exempt is on (config/rules.yaml).
    exempt: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    send_after: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[OutboxStatus] = mapped_column(
        _enum(OutboxStatus, "outbox_status"), server_default=OutboxStatus.PENDING.value
    )
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    last_error: Mapped[str | None] = mapped_column(Text)
    cloud_task_name: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now()


class MessageLog(Base):
    __tablename__ = "message_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    outbox_id: Mapped[int | None] = mapped_column(ForeignKey("outbox.id"))
    joiner_id: Mapped[int | None] = mapped_column(ForeignKey("joiners.id"))
    channel: Mapped[str] = mapped_column(Text)
    recipient: Mapped[str] = mapped_column(Text)
    sent_at: Mapped[datetime] = _now()
    shadow: Mapped[bool] = mapped_column(Boolean)  # true = logged only, not really sent


class AiCall(Base):
    __tablename__ = "ai_calls"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    agent: Mapped[str] = mapped_column(Text)
    input_hash: Mapped[str] = mapped_column(Text)
    output: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    scope: Mapped[str | None] = mapped_column(Text)
    valid: Mapped[bool] = mapped_column(Boolean)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    at: Mapped[datetime] = _now()


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_entity", "entity", "entity_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    at: Mapped[datetime] = _now()
    actor: Mapped[str] = mapped_column(Text)
    entity: Mapped[str] = mapped_column(Text)
    entity_id: Mapped[str] = mapped_column(Text)
    event: Mapped[str] = mapped_column(Text)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))


class Holiday(Base):
    __tablename__ = "holidays"

    # attribute `day` (column "date"): a field named `date` would shadow the type
    day: Mapped[date] = mapped_column("date", Date, primary_key=True)
    name: Mapped[str] = mapped_column(Text)


class JobRun(Base):
    """Once-only flag per sweep or report period, so a retried Scheduler call is a no-op."""

    __tablename__ = "job_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    job: Mapped[str] = mapped_column(Text)
    period_key: Mapped[str] = mapped_column(Text, unique=True)
    status: Mapped[str] = mapped_column(Text)
    at: Mapped[datetime] = _now()
