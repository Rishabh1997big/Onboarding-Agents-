"""Flow A from the recruiter's master sheet (ONB-001): new rows become joiners.

POST /jobs/sync-joiners   Cloud Scheduler (OIDC), `schedule.sync_joiners` in config/rules.yaml.

- The sheet is SHEET_MASTER_ID; its first tab, header in row 1. Columns are found by
  their header text (MASTER_HEADERS, case and punctuation ignored), so their order and
  any extra columns do not matter.
- Only rows with a joining date today or later are read: the sheet also lists people
  who joined long ago, and they must never get onboarding messages.
- A row whose personal email is already an active joiner is left alone: after the
  first import the dashboard is the place to change a joiner. Nothing is updated or
  deleted from the sheet.
- A row that cannot be read (no name, bad date ...) is skipped and reported with its
  row number; the other rows still go in.
- Without offer date the import date is used.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import lru_cache
from typing import Any, Protocol
from urllib.parse import quote

from fastapi import APIRouter, Depends
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import Joiner, JoinerStatus, get_db
from ..messaging.dispatcher import get_now
from ..messaging.policy import IST
from ..security import require_oidc
from ..settings import Settings, get_settings
from . import service
from .api import get_planner
from .schemas import JoinerCreate
from .service import Conflict, Invalid, Planner, audit

log = logging.getLogger(__name__)
router = APIRouter(tags=["joiners"])
ACTOR = "sheet:master"
SHEETS = "https://sheets.googleapis.com/v4/spreadsheets"

# Header text (any of these) -> JoinerCreate field. Confirm the real headers with the
# recruiters; adding an alias here needs no other change.
MASTER_HEADERS: dict[str, tuple[str, ...]] = {
    "name": ("name", "full name", "candidate name", "employee name", "joiner name"),
    "personal_email": (
        "personal email",
        "personal email id",
        "email",
        "email id",
        "candidate email",
    ),
    "work_email": ("work email", "official email", "company email"),
    "emp_code": ("emp code", "employee code", "employee id", "emp id"),
    "designation": ("designation", "title", "job title", "role"),
    "department": ("department", "team"),
    "offer_accepted_on": (
        "offer accepted on",
        "offer accepted",
        "offer acceptance date",
        "offer date",
    ),
    "doj": ("doj", "date of joining", "joining date"),
    "work_mode": ("work mode", "mode", "wfo wfh"),
    "is_vts": ("vts", "is vts", "vts joiner"),
    "is_fresher": ("fresher", "is fresher"),
    "is_finance_hr": ("finance hr", "finance or hr", "is finance hr"),
    "laptop_type": ("laptop", "laptop type"),
    "seat": ("seat", "seat number", "seat no"),
    "delivery_address": ("delivery address", "address", "laptop delivery address"),
    "birth_date": ("birth date", "date of birth", "dob", "birthday"),
}

DATE_FIELDS = {"offer_accepted_on", "doj", "birth_date"}
BOOL_FIELDS = {"is_vts", "is_fresher", "is_finance_hr"}
_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d-%b-%Y",
    "%d-%b-%y",
    "%d %b %Y",
    "%d %B %Y",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%b %d, %Y",
    "%B %d, %Y",
)
_TRUE = {"yes", "y", "true", "1", "x"}
_FALSE = {"no", "n", "false", "0", ""}
_MODES = {
    "wfo": "wfo",
    "office": "wfo",
    "work from office": "wfo",
    "wfh": "wfh",
    "home": "wfh",
    "work from home": "wfh",
    "remote": "wfh",
    "hybrid": "wfh",
}


def _norm(text: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()


_FIELD_OF = {_norm(h): f for f, hs in MASTER_HEADERS.items() for h in hs}


class SheetReader(Protocol):
    def rows(self, sheet_id: str) -> list[list[str]]:
        """Every row of the first tab, header first."""
        ...


class NoSheet:
    def rows(self, sheet_id: str) -> list[list[str]]:
        return []


class GoogleSheetReader:
    def __init__(self, session) -> None:
        self.session = session

    def rows(self, sheet_id: str) -> list[list[str]]:
        resp = self.session.request(
            "GET",
            f"{SHEETS}/{sheet_id}/values/{quote('A1:ZZ', safe='')}",
            params={"valueRenderOption": "FORMATTED_VALUE"},
            timeout=30,
        )
        resp.raise_for_status()
        return resp.json().get("values", [])


@lru_cache(maxsize=1)
def get_sheet_reader() -> SheetReader:
    settings = get_settings()
    if settings.use_stub_clients:
        return NoSheet()
    from ..clients import google_auth as ga

    settings.require("workspace_sa", "mail_from")
    creds = ga.delegated_credentials(settings.workspace_sa, settings.mail_from, [ga.SHEETS])
    return GoogleSheetReader(ga.session(creds))


# ---- reading one row -----------------------------------------------------------------


class RowError(ValueError):
    pass


def parse_date(text: str) -> date:
    t = text.strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            continue
    raise RowError(f"not a date: {text!r}")


def _bool(text: str, name: str) -> bool:
    t = _norm(text)
    if t in _TRUE:
        return True
    if t in _FALSE:
        return False
    raise RowError(f"{name}: expected yes or no, got {text!r}")


def row_values(header: list[str], row: list[str]) -> dict[str, str]:
    """{field: cell text} for the known, non-empty columns."""
    out: dict[str, str] = {}
    for i, h in enumerate(header):
        f = _FIELD_OF.get(_norm(h))
        cell = row[i].strip() if i < len(row) and row[i] is not None else ""
        if f and cell and f not in out:
            out[f] = cell
    return out


def to_joiner(values: dict[str, str], today: date) -> JoinerCreate:
    data: dict[str, Any] = {}
    for f, text in values.items():
        if f in DATE_FIELDS:
            data[f] = parse_date(text)
        elif f in BOOL_FIELDS:
            data[f] = _bool(text, f)
        elif f == "work_mode":
            mode = _MODES.get(_norm(text))
            if mode is None:
                raise RowError(f"work mode: expected WFO or WFH, got {text!r}")
            data[f] = mode
        else:
            data[f] = text
    missing = [f for f in ("name", "personal_email", "doj", "work_mode") if f not in data]
    if missing:
        raise RowError(f"missing {', '.join(missing)}")
    data.setdefault("offer_accepted_on", min(today, data["doj"]))
    try:
        return JoinerCreate(**data)
    except ValidationError as e:
        first = e.errors()[0]
        raise RowError(f"{'.'.join(map(str, first['loc']))}: {first['msg']}") from e


# ---- the sync ------------------------------------------------------------------------


@dataclass
class SyncResult:
    outcome: str  # synced | not_configured | no_header
    created: list[dict[str, Any]] = field(default_factory=list)
    already: int = 0
    past: int = 0
    errors: list[dict[str, Any]] = field(default_factory=list)


def sync(s: Session, rows: list[list[str]], planner: Planner, today: date) -> SyncResult:
    """Create the joiners the sheet has and we do not. Does not commit."""
    if not rows or not any(_norm(h) in _FIELD_OF for h in rows[0]):
        return SyncResult("no_header")
    header, result = rows[0], SyncResult("synced")
    active = {
        e.lower()
        for e in s.scalars(
            select(func.lower(Joiner.personal_email)).where(Joiner.status == JoinerStatus.ACTIVE)
        )
    }
    for n, row in enumerate(rows[1:], start=2):
        values = row_values(header, row)
        if not values:
            continue  # empty row
        try:
            data = to_joiner(values, today)
        except RowError as e:
            result.errors.append({"row": n, "error": str(e)})
            continue
        if data.doj < today:
            result.past += 1
            continue
        if data.personal_email in active:
            result.already += 1
            continue
        data = data.model_copy(update={"tracked_from": today})  # the agent starts today
        try:
            with s.begin_nested():
                j = service.create_joiner(s, data, planner, ACTOR)
        except (Conflict, Invalid) as e:
            result.errors.append({"row": n, "error": str(e)})
            continue
        active.add(data.personal_email)
        result.created.append({"row": n, "id": j.id, "name": j.name, "doj": j.doj.isoformat()})
    audit(
        s,
        ACTOR,
        "job",
        "sync_joiners",
        "sheet_synced",
        {
            "created": len(result.created),
            "already": result.already,
            "past": result.past,
            "errors": result.errors[:50],
        },
    )
    return result


@router.post("/jobs/sync-joiners", dependencies=[Depends(require_oidc)])
def sync_joiners(
    s: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    planner: Planner = Depends(get_planner),
    reader: SheetReader = Depends(get_sheet_reader),
    now: datetime = Depends(get_now),
) -> dict[str, Any]:
    sheet_id = settings.sheet("master")
    if not sheet_id:
        return {"outcome": "not_configured", "detail": "SHEET_MASTER_ID is not set"}
    r = sync(s, reader.rows(sheet_id), planner, now.astimezone(IST).date())
    s.commit()
    if r.errors:
        log.warning("master sheet: %d rows skipped: %s", len(r.errors), r.errors[:5])
    return {
        "outcome": r.outcome,
        "created": r.created,
        "already": r.already,
        "past": r.past,
        "errors": r.errors,
    }
