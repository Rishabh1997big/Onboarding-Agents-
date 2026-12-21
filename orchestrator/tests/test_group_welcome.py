"""The welcome post (ONB-013 draft, ONB-025 post), decided 2026-12-16: one joiner gets
their own post; everyone joining the same day gets one post together, with one
approval. Pratishtha adds the photo (a group photo for a group) as a reply."""

from __future__ import annotations

from sqlalchemy import select

from onboarding_orchestrator.approvals.service import Actor, decide
from onboarding_orchestrator.db import Approval, Outbox
from onboarding_orchestrator.engine import TaskStatus
from onboarding_orchestrator.joiners import service

from .test_actions import ON, at, fill_details, inst, links, people, sweep  # noqa: F401
from .test_db import D, example

JAN_4 = D(2027, 1, 4)
PRATISHTHA = "pratishtha@bigsteptech.com"


def make(db, planner, people, name: str, doj=JAN_4, details=True):  # noqa: F811
    first = name.split()[0].lower()
    data = example(
        name=name,
        personal_email=f"{first}@gmail.com",
        doj=doj,
        designation="Software Engineer",
        department="Engineering",
    )
    j = service.create_joiner(db, data, planner, "test")
    if details:
        fill_details(db, planner, j, people)
    return j


def drafts(db) -> list[Approval]:
    from onboarding_orchestrator.db import TaskInstance

    q = (
        select(Approval)
        .join(TaskInstance, Approval.task_instance_id == TaskInstance.id)
        .where(TaskInstance.task_code == "ONB-013")
        .order_by(Approval.id)
    )
    return list(db.scalars(q))


def keyed(db, prefix: str) -> list[Outbox]:
    got = db.scalars(select(Outbox).order_by(Outbox.id)).all()
    return [r for r in got if r.idempotency_key.startswith(prefix)]


def ready(db, planner, joiners):
    """ONB-005 done for everyone (details filled in long before), then the draft day:
    Friday 1 Jan, the working day before a Monday 4 Jan start."""
    sweep(db, planner, at(2026, 12, 8, 10, 5))
    for j in joiners:
        assert inst(db, j, "ONB-005").status == TaskStatus.COMPLETED
    sweep(db, planner, at(2027, 1, 1, 10, 5))


def approve(db, planner, a: Approval, decision="approve"):
    d = decide(db, a.id, decision, Actor("test", check_role=False), planner, at(2027, 1, 1, 12))
    db.flush()  # the API commits; inst() below reloads from the database
    return d


def test_one_joiner_gets_their_own_post(db, planner, people):  # noqa: F811
    j = make(db, planner, people, "Asha Rao")
    ready(db, planner, [j])
    [a] = drafts(db)
    assert "group" not in a.draft
    assert a.draft["subject"] == "Welcome Asha Rao to BigStep"
    approve(db, planner, a)
    sweep(db, planner, at(2027, 1, 4, 10, 5))
    [post] = keyed(db, f"grp|ONB-025|a0|post|approval{a.id}")
    assert post.recipient == "spaces/TEAM_OFFICIAL"
    [note] = keyed(db, f"grp|ONB-025|a0|notify|approval{a.id}|")
    assert note.recipient == PRATISHTHA
    assert "Asha Rao" in note.payload["body"] and "photo" in note.payload["body"]
    assert inst(db, j, "ONB-025").status == TaskStatus.COMPLETED


def test_same_day_joiners_share_one_draft_one_approval_and_one_post(db, planner, people):  # noqa: F811
    group = [make(db, planner, people, n) for n in ("Asha Rao", "Ravi Kumar", "Meena Shah")]
    ready(db, planner, group)
    [a] = drafts(db)
    assert sorted(a.draft["group"]) == sorted(inst(db, j, "ONB-013").id for j in group)
    assert a.draft["for"] == "Asha Rao, Meena Shah and Ravi Kumar"
    assert a.draft["subject"] == "Welcome to our new joiners"
    for name in ("Asha Rao", "Ravi Kumar", "Meena Shah"):
        assert f"{name}, Software Engineer in Engineering, with Manish Manager" in a.draft["body"]
    [review] = keyed(db, f"j{group[0].id}|ONB-013|review|{a.id}|")
    assert "Asha Rao, Meena Shah and Ravi Kumar" in review.payload["subject"]
    for j in group:
        assert inst(db, j, "ONB-013").status == TaskStatus.WAITING_FOR_APPROVAL
    sweep(db, planner, at(2027, 1, 1, 11))
    assert len(drafts(db)) == 1  # nobody gets a second draft

    approve(db, planner, a)
    for j in group:
        assert inst(db, j, "ONB-013").status == TaskStatus.COMPLETED
    sweep(db, planner, at(2027, 1, 4, 10, 5))
    [post] = keyed(db, "grp|ONB-025|a0|post|")
    assert post.payload["body"] == a.draft["body"]
    [note] = keyed(db, "grp|ONB-025|a0|notify|")
    assert "Asha Rao, Meena Shah and Ravi Kumar" in note.payload["body"]
    for j in group:
        assert inst(db, j, "ONB-025").status == TaskStatus.COMPLETED


def test_rejecting_the_group_draft_sends_everyone_back_to_hr(db, planner, people):  # noqa: F811
    group = [make(db, planner, people, n) for n in ("Asha Rao", "Ravi Kumar")]
    ready(db, planner, group)
    [a] = drafts(db)
    approve(db, planner, a, "reject")
    for j in group:
        assert inst(db, j, "ONB-013").status == TaskStatus.IN_PROGRESS
    sweep(db, planner, at(2027, 1, 4, 10, 5))
    assert keyed(db, "grp|ONB-025|") == []


def test_different_days_get_different_posts(db, planner, people):  # noqa: F811
    monday = make(db, planner, people, "Asha Rao")
    tuesday = make(db, planner, people, "Ravi Kumar", doj=D(2027, 1, 5))
    ready(db, planner, [monday, tuesday])
    [a] = drafts(db)  # Ravi's draft is due on Monday 4 Jan, not Friday
    assert "group" not in a.draft and inst(db, tuesday, "ONB-013").status != (
        TaskStatus.WAITING_FOR_APPROVAL
    )


def test_a_joiner_with_missing_details_is_left_out_of_the_group(db, planner, people):  # noqa: F811
    asha = make(db, planner, people, "Asha Rao")
    ravi = make(db, planner, people, "Ravi Kumar")
    late = make(db, planner, people, "Kiran Das", details=False)  # ONB-005 still open
    ready(db, planner, [asha, ravi])
    [a] = drafts(db)
    assert sorted(a.draft["group"]) == sorted(inst(db, j, "ONB-013").id for j in (asha, ravi))
    assert inst(db, late, "ONB-013").status == TaskStatus.NOT_STARTED
