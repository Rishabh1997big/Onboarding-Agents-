"""Turning HTTP results into SendError (retry) or a permanent SendError (give up)."""

from __future__ import annotations

from typing import Any, Protocol

import requests

from .senders import SendError

TIMEOUT = 30  # seconds per call


class HttpSession(Protocol):
    def request(self, method: str, url: str, **kwargs: Any) -> requests.Response: ...


def check(resp: requests.Response, what: str) -> dict[str, Any]:
    """2xx: the JSON body. 429 / 5xx: SendError, worth retrying. Other 4xx: permanent."""
    if resp.status_code < 300:
        return resp.json() if resp.content else {}
    detail = f"{what}: HTTP {resp.status_code} {_reason(resp)}"
    if resp.status_code == 429 or resp.status_code >= 500:
        raise SendError(detail)
    raise SendError(detail, permanent=True)


def _reason(resp: requests.Response) -> str:
    try:
        return str(resp.json().get("error", {}).get("message", ""))[:300]
    except ValueError:
        return resp.text[:300]
