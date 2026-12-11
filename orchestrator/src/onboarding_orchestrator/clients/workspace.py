"""Google Workspace writes the agent's actions make (config/tasks.yaml `actions`).

One class per outbox channel; each has ``send(message) -> provider id`` like the
mail and Chat senders, so the dispatcher's rules (shadow mode, retries, the pilot
list) apply to them too. Every write is safe to repeat:

  calendar     Calendar events.insert with our own event id; 409 -> patch it
  chat_member  Chat memberships.create as the HR mailbox; 409 -> already a member
  chat_space   Chat spaces.setup with a requestId, then the HR Assistant app added
  sheet        Sheets: the joiner's row is found (email, emp code) and updated, or
               appended; columns are found by their header text (HEADERS)
  directory    Admin SDK users.update (title, department, manager); returns the
               user id, which the dispatcher keeps as the joiner's Chat user id
  drive        Drive files.copy into the folder, unless a file of that name is there

Calendar, Chat, Sheets and Drive act as the HR mailbox (WORKSPACE_IMPERSONATE_USER),
the Directory as WORKSPACE_ADMIN_USER, all through domain-wide delegation
(clients/google_auth.py; the scopes are listed there).
"""

from __future__ import annotations

import hashlib
import re
from typing import Any
from urllib.parse import quote

import requests

from .http import TIMEOUT, HttpSession, check
from .senders import Message, SendError

CALENDAR = "https://www.googleapis.com/calendar/v3"
CHAT = "https://chat.googleapis.com/v1"
SHEETS = "https://sheets.googleapis.com/v4/spreadsheets"
DIRECTORY = "https://admin.googleapis.com/admin/directory/v1"
DRIVE = "https://www.googleapis.com/drive/v3"


class _Client:
    what = "google"

    def __init__(self, session: HttpSession) -> None:
        self.session = session

    def _call(self, method: str, url: str, **kw) -> requests.Response:
        try:
            return self.session.request(method, url, timeout=TIMEOUT, **kw)
        except requests.exceptions.RequestException as e:
            # Every write here is safe to repeat, so a network error is worth a retry.
            raise SendError(f"{self.what}: {type(e).__name__}: {e}") from e


class CalendarWriter(_Client):
    """Books the session on the HR mailbox's calendar and invites the attendees."""

    what = "calendar"

    def send(self, message: Message) -> str | None:
        p = message.payload
        event = {
            "summary": p["summary"],
            "description": p.get("description", ""),
            "start": {"dateTime": p["start"]},
            "end": {"dateTime": p["end"]},
            "attendees": [{"email": e} for e in p.get("attendees", [])],
        }
        base = f"{CALENDAR}/calendars/primary/events"
        resp = self._call(
            "POST", base, params={"sendUpdates": "all"}, json={"id": p["event_id"], **event}
        )
        if resp.status_code == 409:  # booked before: bring it up to date
            resp = self._call(
                "PATCH", f"{base}/{p['event_id']}", params={"sendUpdates": "all"}, json=event
            )
        return check(resp, "calendar event").get("id")


class ChatMemberWriter(_Client):
    """Adds the joiner to a Chat space (the HR mailbox must be a manager of it)."""

    what = "chat member"

    def send(self, message: Message) -> str | None:
        space = message.recipient
        member = message.payload["member"]  # users/<email> works with user auth
        resp = self._call(
            "POST", f"{CHAT}/{space}/members", json={"member": {"name": member, "type": "HUMAN"}}
        )
        if resp.status_code == 409:
            return f"{space}: already a member"
        return check(resp, "chat membership").get("name")


class ChatSpaceCreator(_Client):
    """Creates a space with the joiner and adds the HR Assistant app (timesheet
    reminders, ONB-028). The requestId makes a repeat return the same space."""

    what = "chat space"

    def send(self, message: Message) -> str | None:
        p = message.payload
        request_id = hashlib.sha256(message.idempotency_key.encode()).hexdigest()[:32]
        resp = self._call(
            "POST",
            f"{CHAT}/spaces:setup",
            json={
                "requestId": request_id,
                "space": {"spaceType": "SPACE", "displayName": p["display_name"]},
                "memberships": [{"member": {"name": p["member"], "type": "HUMAN"}}],
            },
        )
        space = check(resp, "chat space setup")["name"]
        app = self._call(
            "POST", f"{CHAT}/{space}/members", json={"member": {"name": "users/app", "type": "BOT"}}
        )
        if app.status_code != 409:
            check(app, "chat add app")
        return space


# Sheet header text (any of these, case and punctuation ignored) -> the value it holds.
HEADERS: dict[str, tuple[str, ...]] = {
    "name": ("name", "employee name", "full name", "employee"),
    "email": (
        "email",
        "e-mail",
        "work email",
        "official email",
        "email id",
        "e-mail id",
        "mail id",
    ),
    "personal_email": ("personal email", "personal email id"),
    "emp_code": ("emp code", "employee code", "employee id", "emp id"),
    "designation": ("designation", "title", "job title"),
    "department": ("department", "team"),
    "doj": ("doj", "date of joining", "joining date"),
    "manager": ("manager", "reporting manager"),
    "mentor": ("mentor",),
    "domain_owner": ("domain owner",),
    "work_mode": ("work mode", "mode"),
    "laptop": ("laptop", "laptop type"),
    "seat": ("seat", "seat number", "seat no"),
    "birth_date": ("birth date", "date of birth", "dob", "birthday"),
}


def _norm(text: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()


_MEANING = {_norm(h): meaning for meaning, hs in HEADERS.items() for h in hs}


def column_letter(n: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA."""
    out = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def row_for(header: list[Any], values: dict[str, Any], existing: list[Any] | None) -> list[Any]:
    """The joiner's row under this header: known columns filled, others kept."""
    row = list(existing or []) + [""] * (len(header) - len(existing or []))
    for i, h in enumerate(header):
        meaning = _MEANING.get(_norm(h))
        if meaning and values.get(meaning) not in (None, ""):
            row[i] = values[meaning]
    return row


class SheetWriter(_Client):
    """Writes the joiner's row in the first tab of a spreadsheet (header in row 1)."""

    what = "sheet"

    def send(self, message: Message) -> str | None:
        sheet_id, p = message.recipient, message.payload
        got = check(
            self._call("GET", f"{SHEETS}/{sheet_id}/values/{quote('A1:ZZ', safe='')}"),
            "sheet read",
        )
        rows = got.get("values", [])
        tab = got.get("range", "Sheet1!A1").rsplit("!", 1)[0]
        if not rows or not any(_norm(h) in _MEANING for h in rows[0]):
            raise SendError(
                f"sheet {p.get('sheet')}: no known column headers in row 1", permanent=True
            )
        header = rows[0]
        match = {_norm(m) for m in p.get("match", [])}
        found = next(
            (i for i, r in enumerate(rows[1:], start=2) if match & {_norm(c) for c in r}), None
        )
        existing = rows[found - 1] if found else None
        row = row_for(header, p["values"], existing)
        last = column_letter(len(row) - 1)
        if found:
            rng = f"{tab}!A{found}:{last}{found}"
            resp = self._call(
                "PUT",
                f"{SHEETS}/{sheet_id}/values/{quote(rng, safe='')}",
                params={"valueInputOption": "USER_ENTERED"},
                json={"range": rng, "majorDimension": "ROWS", "values": [row]},
            )
            check(resp, "sheet update")
            return f"{p.get('sheet')}: row {found} updated"
        rng = f"{tab}!A1:{last}1"
        resp = self._call(
            "POST",
            f"{SHEETS}/{sheet_id}/values/{quote(rng, safe='')}:append",
            params={"valueInputOption": "USER_ENTERED", "insertDataOption": "INSERT_ROWS"},
            json={"majorDimension": "ROWS", "values": [row]},
        )
        updated = check(resp, "sheet append").get("updates", {}).get("updatedRange", "")
        return f"{p.get('sheet')}: appended {updated}".strip()


class DirectoryWriter(_Client):
    """Sets the joiner's job title, department and manager in the Admin console."""

    what = "directory"

    def send(self, message: Message) -> str | None:
        p = message.payload
        body = {
            "organizations": [
                {"title": p.get("title"), "department": p.get("department"), "primary": True}
            ],
            "relations": [{"type": "manager", "value": p["manager_email"]}],
        }
        resp = self._call("PUT", f"{DIRECTORY}/users/{quote(message.recipient)}", json=body)
        return check(resp, "directory update").get("id")


class DriveSaver(_Client):
    """Copies the background-check report into the HR folder under a standard name."""

    what = "drive"

    def send(self, message: Message) -> str | None:
        folder, p = message.recipient, message.payload
        name = p["name"].replace("\\", "\\\\").replace("'", "\\'")
        common = {"supportsAllDrives": "true"}
        found = check(
            self._call(
                "GET",
                f"{DRIVE}/files",
                params={
                    **common,
                    "includeItemsFromAllDrives": "true",
                    "q": f"'{folder}' in parents and name = '{name}' and trashed = false",
                    "fields": "files(id)",
                },
            ),
            "drive search",
        ).get("files", [])
        if found:
            return found[0]["id"]
        resp = self._call(
            "POST",
            f"{DRIVE}/files/{p['file_id']}/copy",
            params=common,
            json={"name": p["name"], "parents": [folder]},
        )
        return check(resp, "drive copy").get("id")
