"""Calendar, Chat space, Sheets, Directory and Drive writers against a fake HTTP
session (no network)."""

from __future__ import annotations

import pytest
import requests

from onboarding_orchestrator.clients import Message, SendError
from onboarding_orchestrator.clients.chat import ChatSender
from onboarding_orchestrator.clients.workspace import (
    CalendarWriter,
    ChatMemberWriter,
    ChatSpaceCreator,
    DirectoryWriter,
    DriveSaver,
    SheetWriter,
    column_letter,
    row_for,
)
from onboarding_orchestrator.messaging.dispatcher import _remember_chat_user

from .test_clients import FakeSession, resp

KEY = "j1|ONB-043|a0|invite1799999999|balram@bigsteptech.com"


def msg(channel: str, recipient: str, **payload) -> Message:
    return Message(channel, recipient, payload, KEY)


# ---- Calendar ------------------------------------------------------------------


EVENT = {
    "event_id": "ob1t043",
    "summary": "Data security session",
    "description": "With Balram",
    "start": "2027-01-04T15:00:00+05:30",
    "end": "2027-01-04T16:00:00+05:30",
    "attendees": ["balram@bigsteptech.com", "joiner@gmail.com"],
}


def test_calendar_books_with_our_id_and_invites_everyone():
    s = FakeSession(resp(200, {"id": "ob1t043"}))
    assert CalendarWriter(s).send(msg("calendar", "balram@bigsteptech.com", **EVENT)) == "ob1t043"
    method, url, kw = s.calls[0]
    assert (method, url.endswith("/calendars/primary/events")) == ("POST", True)
    assert kw["params"] == {"sendUpdates": "all"}
    assert kw["json"]["id"] == "ob1t043"
    assert kw["json"]["attendees"] == [
        {"email": "balram@bigsteptech.com"},
        {"email": "joiner@gmail.com"},
    ]


def test_calendar_repeat_updates_the_same_event():
    s = FakeSession(resp(409), resp(200, {"id": "ob1t043"}))
    assert CalendarWriter(s).send(msg("calendar", "x", **EVENT)) == "ob1t043"
    method, url, kw = s.calls[1]
    assert (method, url.endswith("/events/ob1t043")) == ("PATCH", True)
    assert "id" not in kw["json"]


# ---- Chat ----------------------------------------------------------------------


def test_chat_posts_straight_into_a_space():
    s = FakeSession(resp(200, {"name": "spaces/TEAM/messages/1"}))
    m = msg("chat", "spaces/TEAM", subject="", body="Please welcome Example!")
    assert ChatSender(s).send(m) == "spaces/TEAM/messages/1"
    assert len(s.calls) == 1  # no findDirectMessage for a space
    assert s.calls[0][2]["json"] == {"text": "Please welcome Example!"}


def test_member_is_added_once():
    s = FakeSession(resp(200, {"name": "spaces/A/members/1"}), resp(409))
    w = ChatMemberWriter(s)
    m = msg("chat_member", "spaces/A", member="users/joiner@bigsteptech.com")
    assert w.send(m) == "spaces/A/members/1"
    assert w.send(m) == "spaces/A: already a member"
    assert s.calls[0][2]["json"] == {
        "member": {"name": "users/joiner@bigsteptech.com", "type": "HUMAN"}
    }


def test_space_is_set_up_with_the_joiner_and_the_app():
    s = FakeSession(resp(200, {"name": "spaces/NEW"}), resp(200, {}))
    m = msg("chat_space", "j@bigsteptech.com", display_name="Timesheets", member="users/j@x")
    assert ChatSpaceCreator(s).send(m) == "spaces/NEW"
    setup = s.calls[0][2]["json"]
    assert setup["space"] == {"spaceType": "SPACE", "displayName": "Timesheets"}
    assert len(setup["requestId"]) == 32  # same key, same request id: no second space
    assert s.calls[1][2]["json"]["member"] == {"name": "users/app", "type": "BOT"}


# ---- Sheets --------------------------------------------------------------------


VALUES = {"name": "Example Joiner", "email": "e@bigsteptech.com", "doj": "2027-01-04"}


def test_columns_are_found_by_header_text():
    header = ["S.No", "Employee Name", "E-mail ID", "Date of Joining", "Notes"]
    assert row_for(header, VALUES, None) == [
        "",
        "Example Joiner",
        "e@bigsteptech.com",
        "2027-01-04",
        "",
    ]
    kept = row_for(header, VALUES, ["7", "Old", "e@bigsteptech.com", "", "keep me"])
    assert kept == ["7", "Example Joiner", "e@bigsteptech.com", "2027-01-04", "keep me"]
    assert [column_letter(i) for i in (0, 25, 26, 27)] == ["A", "Z", "AA", "AB"]


def sheet(**over) -> Message:
    payload = {"sheet": "order", "match": ["e@bigsteptech.com"], "values": VALUES} | over
    return Message("sheet", "SHEET1", payload, KEY)


READ = {
    "range": "'Joiners 2027'!A1:ZZ1000",
    "values": [["Name", "Email", "DOJ"], ["Someone", "s@bigsteptech.com", "2026-01-01"]],
}


def test_new_joiner_row_is_appended():
    s = FakeSession(resp(200, READ), resp(200, {"updates": {"updatedRange": "x!A3:C3"}}))
    assert SheetWriter(s).send(sheet()) == "order: appended x!A3:C3"
    method, url, kw = s.calls[1]
    assert method == "POST" and url.endswith(":append")
    assert "%27Joiners%202027%27%21A1%3AC1" in url
    assert kw["json"]["values"] == [["Example Joiner", "e@bigsteptech.com", "2027-01-04"]]


def test_existing_row_is_updated_not_duplicated():
    read = READ | {"values": READ["values"] + [["Ex", "E@bigsteptech.com", ""]]}
    s = FakeSession(resp(200, read), resp(200, {}))
    assert SheetWriter(s).send(sheet()) == "order: row 3 updated"
    method, _, kw = s.calls[1]
    assert method == "PUT" and kw["json"]["range"] == "'Joiners 2027'!A3:C3"


def test_sheet_without_known_headers_fails_for_good():
    s = FakeSession(resp(200, {"range": "S!A1", "values": [["foo", "bar"]]}))
    with pytest.raises(SendError) as e:
        SheetWriter(s).send(sheet())
    assert e.value.permanent


# ---- Directory and Drive --------------------------------------------------------


def test_directory_sets_title_department_and_manager():
    s = FakeSession(resp(200, {"id": "1122334455"}))
    m = msg(
        "directory",
        "e@bigsteptech.com",
        title="Software Engineer",
        department="Engineering",
        manager_email="m@bigsteptech.com",
    )
    assert DirectoryWriter(s).send(m) == "1122334455"
    _, url, kw = s.calls[0]
    assert url.endswith("/users/e%40bigsteptech.com")
    assert kw["json"]["relations"] == [{"type": "manager", "value": "m@bigsteptech.com"}]


def test_directory_id_becomes_the_joiners_chat_id(db, planner):
    from onboarding_orchestrator.joiners import service

    from .test_db import example

    j = service.create_joiner(db, example(), planner, "test")
    _remember_chat_user(db, j.id, "1122334455")
    assert j.chat_user_id == "users/1122334455"
    _remember_chat_user(db, j.id, "999")  # set once; HR can change it
    assert j.chat_user_id == "users/1122334455"


def test_drive_copies_the_report_once():
    m = msg("drive", "FOLDER", file_id="REPORT", name="E1 - Example - Background check - 2027")
    s = FakeSession(resp(200, {"files": []}), resp(200, {"id": "COPY"}))
    assert DriveSaver(s).send(m) == "COPY"
    method, url, kw = s.calls[1]
    assert (method, url.endswith("/files/REPORT/copy")) == ("POST", True)
    assert kw["json"] == {"name": m.payload["name"], "parents": ["FOLDER"]}
    again = FakeSession(resp(200, {"files": [{"id": "COPY"}]}))
    assert DriveSaver(again).send(m) == "COPY"
    assert len(again.calls) == 1


def test_network_error_is_worth_a_retry():
    s = FakeSession(requests.exceptions.ConnectionError("down"))
    with pytest.raises(SendError) as e:
        DriveSaver(s).send(msg("drive", "F", file_id="R", name="n"))
    assert not e.value.permanent
