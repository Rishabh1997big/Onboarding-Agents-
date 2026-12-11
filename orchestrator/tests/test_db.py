"""Joiners and task instances in PostgreSQL, checked against Task Tracker v2."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from onboarding_orchestrator.db import AuditLog, Base, Joiner, JoinerStatus, TaskInstance
from onboarding_orchestrator.engine import Health, TaskStatus, WorkMode
from onboarding_orchestrator.joiners import service
from onboarding_orchestrator.joiners.schemas import JoinerCreate, JoinerUpdate
from onboarding_orchestrator.joiners.service import Conflict, Invalid, NotFound

from .conftest import alembic_config
from .test_engine import TODAY, TRACKER_DUE

D = date


def example(**overrides) -> JoinerCreate:
    """The tracker's example joiner."""
    data = {
        "name": "Example Joiner",
        "personal_email": "example.joiner@gmail.com",
        "offer_accepted_on": D(2026, 12, 7),
        "doj": D(2027, 1, 4),
        "work_mode": WorkMode.WFO,
        "is_fresher": True,
        "is_senior": False,
    }
    return JoinerCreate(**(data | overrides))


def tasks_of(j: Joiner) -> dict[str, TaskInstance]:
    return {t.task_code: t for t in j.tasks}


def events(db, joiner_id: int) -> list[str]:
    return [a.event for a in service.audit_trail(db, joiner_id)]


# --- migrations -----------------------------------------------------------------


def test_migrations_match_models(db_engine):
    with db_engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []


def test_migration_downgrades_and_upgrades(db_engine):
    with db_engine.begin() as conn:
        command.downgrade(alembic_config(conn), "base")
        left = conn.scalar(text("select count(*) from pg_tables where schemaname = 'public'"))
        command.upgrade(alembic_config(conn), "head")
    assert left == 1  # only alembic_version


# --- planning -------------------------------------------------------------------


def test_example_joiner_plans_tracker_due_dates(db, planner):
    j = service.create_joiner(db, example(), planner, "test")
    t = tasks_of(j)
    assert sorted(t) == [f"ONB-{n:03d}" for n in range(1, 63)]  # placeholders not planned
    assert sum(x.applicable for x in t.values()) == 57
    assert {c: x.due_on for c, x in t.items() if x.applicable} == {
        c: d for c, d in TRACKER_DUE.items() if t[c].applicable
    }
    assert {x.catalog_version for x in t.values()} == {planner.version}


def test_dashboard_from_database_matches_tracker(db, planner):
    j = service.create_joiner(db, example(), planner, "test")
    db.expire_all()
    _, s = service.assess(service.get_joiner(db, j.id), planner, TODAY)
    assert (s.applicable, s.completed, s.overdue) == (57, 0, 5)
    assert dict(s.overdue_by_owner) == {
        "hr_ai_agent": 2,
        "pratishtha": 1,
        "recruiter": 1,
        "new_joiner": 1,
    }


def test_planning_twice_changes_nothing(db, planner):
    j = service.create_joiner(db, example(), planner, "test")
    assert service.sync_tasks(db, j, planner) == []
    n = db.scalars(select(TaskInstance.id).where(TaskInstance.joiner_id == j.id)).all()
    assert len(n) == 62


def test_senior_answer_replans_onb_037(db, planner):
    j = service.create_joiner(db, example(is_senior=None), planner, "test")
    assert tasks_of(j)["ONB-037"].applicable  # unknown: the question is still asked
    service.update_joiner(db, j.id, JoinerUpdate(is_senior=False), planner, "pratishtha")
    assert not tasks_of(j)["ONB-037"].applicable
    assert tasks_of(j)["ONB-037"].due_on is None
    assert events(db, j.id)[-2:] == ["updated", "tasks_replanned"]


def test_doj_change_moves_open_tasks_but_keeps_completed_history(db, planner):
    j = service.create_joiner(db, example(), planner, "test")
    done_on = D(2026, 12, 7)
    service.set_task_status(db, j.id, "ONB-001", TaskStatus.COMPLETED, done_on, "hr")
    before = tasks_of(j)["ONB-021"].due_on
    service.update_joiner(db, j.id, JoinerUpdate(doj=D(2027, 1, 11)), planner, "hr")
    t = tasks_of(j)
    assert t["ONB-021"].due_on == before + timedelta(days=7)
    assert (t["ONB-001"].status, t["ONB-001"].completed_on) == (TaskStatus.COMPLETED, done_on)


def test_update_with_no_real_change_is_not_logged(db, planner):
    j = service.create_joiner(db, example(), planner, "test")
    n = len(events(db, j.id))
    service.update_joiner(db, j.id, JoinerUpdate(is_fresher=True), planner, "hr")
    assert len(events(db, j.id)) == n


def test_offer_after_doj_rejected(db, planner):
    j = service.create_joiner(db, example(), planner, "test")
    with pytest.raises(Invalid):
        service.update_joiner(db, j.id, JoinerUpdate(doj=D(2026, 12, 1)), planner, "hr")


# --- task status ----------------------------------------------------------------


def test_complete_on_time_and_repeat_is_idempotent(db, planner):
    j = service.create_joiner(db, example(), planner, "test")
    due = tasks_of(j)["ONB-001"].due_on
    service.set_task_status(db, j.id, "onb-001", TaskStatus.COMPLETED, due, "recruiter")
    service.set_task_status(db, j.id, "ONB-001", TaskStatus.COMPLETED, due, "recruiter")
    assert events(db, j.id).count("status_changed") == 1
    rows, s = service.assess(j, planner, TODAY)
    assert next(r for r in rows if r.code == "ONB-001").health == Health.DONE_ON_TIME
    assert (s.completed, s.overdue) == (1, 4)
    assert tasks_of(j)["ONB-001"].completed_by == "recruiter"


def test_reopening_clears_completion(db, planner):
    j = service.create_joiner(db, example(), planner, "test")
    service.set_task_status(db, j.id, "ONB-001", TaskStatus.COMPLETED, D(2026, 12, 8), "hr")
    service.set_task_status(db, j.id, "ONB-001", TaskStatus.IN_PROGRESS, None, "hr")
    t = tasks_of(j)["ONB-001"]
    assert (t.completed_on, t.completed_at, t.completed_by) == (None, None, None)


@pytest.mark.parametrize(
    ("code", "status", "on", "error"),
    [
        ("ONB-999", TaskStatus.COMPLETED, D(2026, 12, 8), NotFound),
        ("ONB-018", TaskStatus.COMPLETED, D(2026, 12, 8), Invalid),  # VTS only
        ("ONB-001", TaskStatus.COMPLETED, D(2099, 1, 1), Invalid),  # future
        ("ONB-001", TaskStatus.COMPLETED, D(2026, 12, 1), Invalid),  # before offer
        ("ONB-001", TaskStatus.IN_PROGRESS, D(2026, 12, 8), Invalid),  # date without done
    ],
)
def test_bad_status_changes(db, planner, code, status, on, error):
    j = service.create_joiner(db, example(), planner, "test")
    with pytest.raises(error):
        service.set_task_status(db, j.id, code, status, on, "hr")


# --- integrity ------------------------------------------------------------------


def test_one_active_joiner_per_personal_email(db, planner):
    j = service.create_joiner(db, example(), planner, "test")
    with pytest.raises(Conflict):
        service.create_joiner(
            db, example(personal_email="EXAMPLE.Joiner@gmail.com"), planner, "test"
        )
    service.update_joiner(db, j.id, JoinerUpdate(status=JoinerStatus.WITHDRAWN), planner, "hr")
    again = service.create_joiner(db, example(), planner, "test")  # a re-offer is allowed
    assert again.id != j.id


def test_database_rejects_bad_rows(db, planner):
    j = service.create_joiner(db, example(), planner, "test")
    with pytest.raises(IntegrityError), db.begin_nested():
        db.execute(text("update joiners set doj = '2026-01-01' where id = :i"), {"i": j.id})
    with pytest.raises(IntegrityError), db.begin_nested():
        db.execute(
            text("update task_instances set status = 'completed' where joiner_id = :i"),
            {"i": j.id},
        )
    with pytest.raises(IntegrityError), db.begin_nested():
        db.execute(text("update joiners set work_mode = 'moon' where id = :i"), {"i": j.id})


def test_audit_trail_records_who_did_what(db, planner):
    j = service.create_joiner(db, example(), planner, "hr")
    service.set_task_status(db, j.id, "ONB-002", TaskStatus.COMPLETED, D(2026, 12, 9), "pratishtha")
    trail = service.audit_trail(db, j.id)
    assert [a.event for a in trail] == ["created", "tasks_planned", "status_changed"]
    assert trail[-1].actor == "pratishtha"
    assert trail[-1].data["to"] == ["completed", "2026-12-09"]
    assert db.scalar(select(AuditLog).where(AuditLog.event == "tasks_planned")).data == {
        "count": 62
    }
