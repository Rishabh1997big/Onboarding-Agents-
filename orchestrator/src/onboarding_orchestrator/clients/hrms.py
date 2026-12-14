"""HRMS internal API: the outbox channel `hrms` (ONB-052, 054, 062).

ASSUMED CONTRACT, to confirm with the existing-agents team (OA-12, questions Message 1,
point 5). Everything that may change is in this file and in Settings:

  base URL      HRMS_BASE_URL
  key           HRMS_ONBOARDING_KEY (from Secret Manager, HRMS_KEY_SECRET), sent in the
                header HRMS_KEY_HEADER (default X-Internal-Key)
  routes        PATHS below, one POST per operation, JSON body = the payload's `data`
                plus `external_ref` (our own id for the joiner, `onboarding-j<id>`)
  repeats       an `Idempotency-Key` header (the outbox key) on every call, and a 409
                (already there) counts as done
  answer        JSON with the record's id in `id` (or `employee_id`), kept as provider id

Errors follow clients/http.py: 429 / 5xx are retried, other 4xx fail the row at once.
A call that may have gone through (the connection dropped after sending) is never retried:
it fails the row with "unclear", so HR checks the HRMS before anything is sent again.
"""

from __future__ import annotations

from typing import Any

import requests

from ..catalog.schema import HrmsOp
from .http import TIMEOUT, HttpSession, check
from .senders import Message, SendError

PATHS: dict[HrmsOp, str] = {
    HrmsOp.CREATE_EMPLOYEE: "/internal/onboarding/employees",
    HrmsOp.OPEN_GOALS: "/internal/onboarding/goals",
    HrmsOp.OPEN_PROBATION_REVIEW: "/internal/onboarding/probation-reviews",
}


class UnclearResult(Exception):
    """The request may have reached the HRMS; the dispatcher records it and never resends."""


class HrmsWriter:
    def __init__(self, session: HttpSession, base_url: str, key: str, key_header: str) -> None:
        if not base_url or not key:
            raise ValueError("HrmsWriter needs HRMS_BASE_URL and HRMS_ONBOARDING_KEY")
        self.session = session
        self.base_url = base_url.rstrip("/")
        self.headers = {key_header: key}

    def send(self, message: Message) -> str | None:
        p = message.payload
        try:
            op = HrmsOp(p.get("op"))
        except ValueError:
            raise SendError(f"hrms: unknown op {p.get('op')!r}", permanent=True) from None
        body: dict[str, Any] = {**(p.get("data") or {}), "external_ref": p.get("external_ref")}
        headers = {**self.headers, "Idempotency-Key": message.idempotency_key}
        url = self.base_url + PATHS[op]
        try:
            resp = self.session.request("POST", url, json=body, headers=headers, timeout=TIMEOUT)
        except requests.exceptions.ConnectTimeout as e:  # never connected: safe to retry
            raise SendError(f"hrms {op}: {type(e).__name__}: {e}") from e
        except requests.exceptions.RequestException as e:  # may have been sent
            raise UnclearResult(f"hrms {op}: {type(e).__name__}: {e}") from e
        if resp.status_code == 409:  # already there: an earlier try, or HR made it by hand
            return _id(_json(resp)) or "exists"
        return _id(check(resp, f"hrms {op}"))


def _json(resp: requests.Response) -> dict[str, Any]:
    try:
        data = resp.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _id(data: dict[str, Any]) -> str | None:
    value = data.get("id") or data.get("employee_id")
    return str(value) if value not in (None, "") else None
