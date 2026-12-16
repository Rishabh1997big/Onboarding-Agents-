"""Group sessions (a calendar action with `shared: true`): Vidit's vision session and
the like are one session for every joiner waiting for it. The host gets one request
and one meeting; each joiner gets their own invite and reminder."""

from __future__ import annotations

from dataclasses import replace

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from onboarding_orchestrator.catalog.schema import Action, ActionKind
from onboarding_orchestrator.db import Audience, Outbox
from onboarding_orchestrator.engine import TaskStatus
from onboarding_orchestrator.joiners import service
from onboarding_orchestrator.messaging.reminders import plan_reminders

from .test_actions import ON, at, client, inst, links, sweep  # noqa: F401 (fixtures)
from .test_db import D, example

VIDIT = "vidit@bigsteptech.com"
JAN_4 = D(2027, 1, 4)


def make(db, planner, name: str, doj=JAN_4):
    first = name.split()[0].lower()
    data = example(name=name, personal_email=f"{first}@gmail.com", doj=doj)
    return service.create_joiner(db, data, planner, "test")


@pytest.fixture
def three(db, planner):
    """Three interns joining together on Mon 4 Jan 2027."""
    return [make(db, planner, n) for n in ("Asha Rao", "Ravi Kumar", "Meena Shah")]


def keyed(db, prefix: str) -> list[Outbox]:
    got = db.scalars(select(Outbox).order_by(Outbox.id)).all()
    return [r for r in got if r.idempotency_key.startswith(prefix)]


def test_only_the_four_group_sessions_are_shared(planner):
    shared = {t.code for t in planner.catalog.active if t.shared_session}
    assert shared == {"ONB-041", "ONB-042", "ONB-043", "ONB-059"}
    assert planner.catalog.get("ONB-037").shared_session is None  # coffee: one person
    with pytest.raises(ValidationError, match="shared only goes with calendar"):
        Action(kind=ActionKind.MESSAGE, shared=True)


def test_the_host_is_asked_once_for_everyone(db, planner, three):
    r = sweep(db, planner, at(2027, 1, 4, 10, 5))
    [ask] = keyed(db, "grp|ONB-041|a0|ask|2027-01-04|")
    assert ask.recipient == VIDIT
    for name in ("Asha Rao", "Ravi Kumar", "Meena Shah"):
        assert name in ask.payload["body"]
    assert ask.payload["subject"] == "Please pick a time: Company vision session with Vidit"
    for j in three:
        assert r.waiting[f"j{j.id} ONB-041"] == ["waiting for a session time"]


def test_one_time_for_the_group_makes_one_meeting(db, planner, three):
    sweep(db, planner, at(2027, 1, 4, 10, 5))
    a, b, c = three
    got = service.set_task_session(db, a.id, "ONB-041", at(2027, 1, 20, 11), "test")
    assert sorted(got.shared_with) == sorted([b.id, c.id])
    sweep(db, planner, at(2027, 1, 4, 11))
    [invite] = keyed(db, "grp|ONB-041|a0|invite")
    assert invite.payload["attendees"] == sorted(
        [VIDIT, "asha@gmail.com", "ravi@gmail.com", "meena@gmail.com"]
    )
    assert invite.payload["start"] == "2027-01-20T11:00:00+05:30"
    assert invite.payload["event_id"].startswith("ob041s")
    assert "Asha Rao, Meena Shah and Ravi Kumar" in invite.payload["description"]
    for j in three:
        i = inst(db, j, "ONB-041")
        assert (i.status, i.session_at) == (TaskStatus.COMPLETED, at(2027, 1, 20, 11))


def test_changing_the_time_moves_the_whole_group(db, planner, three):
    sweep(db, planner, at(2027, 1, 4, 10, 5))
    a, b, c = three
    service.set_task_session(db, a.id, "ONB-041", at(2027, 1, 20, 11), "test")
    got = service.set_task_session(db, b.id, "ONB-041", at(2027, 1, 21, 15), "test")
    assert sorted(got.shared_with) == sorted([a.id, c.id])
    assert {inst(db, j, "ONB-041").session_at for j in three} == {at(2027, 1, 21, 15)}


def test_only_joiners_already_asked_about_share_the_time(db, planner, three):
    later = make(db, planner, "Kiran Das", doj=D(2027, 2, 1))  # not asked about yet
    sweep(db, planner, at(2027, 1, 4, 10, 5))
    got = service.set_task_session(db, three[0].id, "ONB-041", at(2027, 1, 20, 11), "test")
    assert later.id not in got.shared_with
    assert inst(db, later, "ONB-041").session_at is None


def test_a_later_joiner_joins_the_booked_session(db, planner, three):
    sweep(db, planner, at(2027, 1, 4, 10, 5))
    service.set_task_session(db, three[0].id, "ONB-041", at(2027, 1, 20, 11), "test")
    sweep(db, planner, at(2027, 1, 4, 11))
    [first] = keyed(db, "grp|ONB-041|a0|invite")
    late = make(db, planner, "Kiran Das", doj=D(2027, 1, 11))
    sweep(db, planner, at(2027, 1, 11, 10, 5))
    assert keyed(db, "grp|ONB-041|a0|ask|2027-01-11|") == []  # no new request to Vidit
    first_again, second = keyed(db, "grp|ONB-041|a0|invite")
    assert first_again.id == first.id
    assert second.payload["event_id"] == first.payload["event_id"]  # the same meeting
    assert "kiran@gmail.com" in second.payload["attendees"]
    assert len(second.payload["attendees"]) == 5
    assert inst(db, late, "ONB-041").session_at == at(2027, 1, 20, 11)


def test_the_host_gets_one_reminder_and_each_joiner_their_own(db, planner, three):
    sweep(db, planner, at(2027, 1, 4, 10, 5))
    service.set_task_session(db, three[0].id, "ONB-041", at(2027, 1, 20, 11), "test")
    sweep(db, planner, at(2027, 1, 4, 11))
    # Done once the invite went; the session reminder still goes an hour before.
    plan_reminders(db, planner, ON, at(2027, 1, 20, 10, 5))
    [host] = keyed(db, "grp|ONB-041|follow_up:0:minutes_before_session|")
    assert host.recipient == VIDIT
    assert "Asha Rao, Meena Shah and Ravi Kumar" in host.payload["body"]
    own = [
        r
        for r in db.scalars(select(Outbox)).all()
        if "|ONB-041|follow_up:0:minutes_before_session|" in r.idempotency_key
        and r.audience == Audience.JOINER
    ]
    assert len(own) == 3


def test_late_reminders_to_staff_go_once_for_the_group(db, planner, three):
    # ONB-042 (Shweta), due Mon 11 Jan: asked 6 days before (Tue 5 Jan), no time set.
    sweep(db, planner, at(2027, 1, 5, 10, 5))
    [ask] = keyed(db, "grp|ONB-042|a0|ask|2027-01-05|")
    assert ask.recipient == "shweta@bigsteptech.com"
    plan_reminders(db, planner, ON, at(2027, 1, 12, 10, 5))
    late = keyed(db, "grp|ONB-042|escalation:one_day_late|")
    assert {r.recipient for r in late} == {"shweta@bigsteptech.com", "pratishtha@bigsteptech.com"}
    assert len(late) == 2
    assert "Asha Rao, Meena Shah and Ravi Kumar" in late[0].payload["body"]


def test_a_monthly_session_is_one_meeting_for_everyone_that_month(db, planner, three):
    # ONB-059 (Nitish, the 28th at 16:00): nobody is asked, the time is known.
    settings = replace(ON, staff_emails=(*ON.staff_emails, ("nitish", "nitish@bigsteptech.com")))
    sweep(db, planner, at(2027, 1, 28, 10, 5), settings)
    [invite] = keyed(db, "grp|ONB-059|a0|invite")
    assert invite.payload["start"] == "2027-01-28T16:00:00+05:30"
    assert len(invite.payload["attendees"]) == 4
    assert keyed(db, "grp|ONB-059|a0|ask") == []
    assert {inst(db, j, "ONB-059").session_at for j in three} == {at(2027, 1, 28, 16)}


def test_session_route_says_who_else_got_the_time(client, db, planner, three):  # noqa: F811
    sweep(db, planner, at(2027, 1, 4, 10, 5))
    a, b, c = three
    r = client.put(
        f"/api/joiners/{a.id}/tasks/ONB-041/session",
        json={"starts_at": "2027-01-20T11:00:00+05:30"},
    )
    assert r.status_code == 200
    assert sorted(r.json()["shared_with"]) == sorted([b.id, c.id])
