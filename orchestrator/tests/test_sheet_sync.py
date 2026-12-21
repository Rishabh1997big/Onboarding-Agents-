"""Flow A from the master sheet: POST /jobs/sync-joiners (joiners/sheet_sync.py)."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from onboarding_orchestrator.db import Joiner, get_db
from onboarding_orchestrator.engine import WorkMode
from onboarding_orchestrator.joiners import service, sheet_sync
from onboarding_orchestrator.joiners.api import get_planner
from onboarding_orchestrator.main import app
from onboarding_orchestrator.messaging.dispatcher import get_now
from onboarding_orchestrator.messaging.policy import IST
from onboarding_orchestrator.settings import Settings, get_settings

from .test_db import example

TODAY = date(2026, 12, 14)
HEADER = [
    "Candidate Name",
    "Personal Email ID",
    "Date of Joining",
    "Work Mode",
    "VTS?",
    "Fresher",
    "Designation",
    "Notes",
]


class Sheet:
    def __init__(self, rows):
        self.rows_ = rows
        self.read: list[str] = []

    def rows(self, sheet_id):
        self.read.append(sheet_id)
        return self.rows_


def joiners(db) -> list[Joiner]:
    return list(db.scalars(select(Joiner).order_by(Joiner.id)))


def test_new_rows_become_joiners(db, planner):
    rows = [
        HEADER,
        ["Asha Rao", "Asha.Rao@gmail.com", "04-Jan-2027", "WFO", "no", "yes", "SE", "x"],
        ["Ravi Kumar", "ravi@gmail.com", "11/01/2027", "Hybrid", "yes", "no", "", ""],
    ]
    r = sheet_sync.sync(db, rows, planner, TODAY)
    assert r.outcome == "synced" and r.errors == []
    asha, ravi = joiners(db)
    assert (asha.name, asha.personal_email, asha.doj) == (
        "Asha Rao",
        "asha.rao@gmail.com",
        date(2027, 1, 4),
    )
    assert asha.work_mode == WorkMode.WFO and asha.is_fresher and not asha.is_vts
    assert asha.designation == "SE"
    assert asha.offer_accepted_on == TODAY  # no offer column: the import date
    assert asha.tracked_from == TODAY  # the agent takes them on the day they are imported
    assert ravi.doj == date(2027, 1, 11)  # dd/mm/yyyy
    assert ravi.work_mode == WorkMode.WFH and ravi.is_vts
    assert asha.tasks, "tasks are planned like a joiner added on the dashboard"
    assert [c["row"] for c in r.created] == [2, 3]


def test_running_again_creates_nobody(db, planner):
    rows = [HEADER, ["Asha Rao", "asha.rao@gmail.com", "2027-01-04", "WFO", "", "", "", ""]]
    sheet_sync.sync(db, rows, planner, TODAY)
    r = sheet_sync.sync(db, rows, planner, TODAY)
    assert (len(r.created), r.already) == (0, 1)
    assert len(joiners(db)) == 1


def test_an_existing_dashboard_joiner_is_left_alone(db, planner):
    service.create_joiner(db, example(), planner, "dash:hr")
    rows = [
        HEADER,
        ["Someone Else", "example.joiner@gmail.com", "2027-01-04", "WFH", "", "", "", ""],
    ]
    r = sheet_sync.sync(db, rows, planner, TODAY)
    assert r.already == 1
    [j] = joiners(db)
    assert j.name == "Example Joiner" and j.work_mode == WorkMode.WFO


def test_people_who_joined_before_today_are_never_imported(db, planner):
    rows = [HEADER, ["Old Timer", "old@gmail.com", "01-Mar-2024", "WFO", "", "", "", ""]]
    r = sheet_sync.sync(db, rows, planner, TODAY)
    assert (r.past, r.created) == (1, [])
    assert joiners(db) == []


@pytest.mark.parametrize(
    ("row", "error"),
    [
        (["", "a@gmail.com", "2027-01-04", "WFO"], "missing name"),
        (["A", "a@gmail.com", "someday", "WFO"], "not a date"),
        (["A", "a@gmail.com", "2027-01-04", "Mars"], "work mode"),
        (["A", "not-an-email", "2027-01-04", "WFO"], "personal_email"),
        (["A", "a@gmail.com", "2027-01-04", "WFO", "maybe"], "is_vts"),
    ],
)
def test_bad_rows_are_reported_and_the_rest_go_in(db, planner, row, error):
    good = ["Good Row", "good@gmail.com", "2027-01-04", "WFO"]
    r = sheet_sync.sync(db, [HEADER, row, good], planner, TODAY)
    assert len(r.errors) == 1 and r.errors[0]["row"] == 2
    assert error in r.errors[0]["error"]
    assert [j.name for j in joiners(db)] == ["Good Row"]


def test_a_sheet_without_known_headers_is_refused(db, planner):
    r = sheet_sync.sync(db, [["Col A", "Col B"], ["x", "y"]], planner, TODAY)
    assert r.outcome == "no_header" and joiners(db) == []


def test_offer_date_column_is_used(db, planner):
    rows = [
        ["Name", "Email", "DOJ", "Mode", "Offer Accepted On"],
        ["A B", "ab@gmail.com", "2027-01-04", "WFO", "07-Dec-2026"],
    ]
    sheet_sync.sync(db, rows, planner, TODAY)
    assert joiners(db)[0].offer_accepted_on == date(2026, 12, 7)


@pytest.fixture
def call(db, planner):
    def go(settings: Settings, sheet: Sheet):
        app.dependency_overrides.update(
            {
                get_db: lambda: db,
                get_planner: lambda: planner,
                get_settings: lambda: settings,
                sheet_sync.get_sheet_reader: lambda: sheet,
                get_now: lambda: datetime(2026, 12, 14, 9, 5, tzinfo=IST),
            }
        )
        try:
            return TestClient(app).post("/jobs/sync-joiners")
        finally:
            app.dependency_overrides.clear()

    return go


def test_route_reads_the_master_sheet(call, db):
    sheet = Sheet([HEADER, ["Asha Rao", "asha@gmail.com", "2027-01-04", "WFO"]])
    settings = Settings(allow_unauthenticated_dev=True, sheets=(("master", "SHEET123"),))
    r = call(settings, sheet)
    assert r.status_code == 200
    assert r.json()["outcome"] == "synced" and len(r.json()["created"]) == 1
    assert sheet.read == ["SHEET123"]


def test_route_without_a_master_sheet(call):
    r = call(Settings(allow_unauthenticated_dev=True), Sheet([]))
    assert r.json()["outcome"] == "not_configured"


def test_route_needs_a_token(call):
    assert call(Settings(sheets=(("master", "S"),)), Sheet([])).status_code == 401


@pytest.mark.parametrize(
    ("text", "day"),
    [
        ("2027-01-04", 4),
        ("04-Jan-2027", 4),
        ("4 January 2027", 4),
        ("05/01/2027", 5),
        ("Jan 6, 2027", 6),
    ],
)
def test_dates(text, day):
    assert sheet_sync.parse_date(text) == date(2027, 1, day)
