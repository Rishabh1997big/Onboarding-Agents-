"""Calls to the onboarding-agent service (Gemini through ADK; agent/ in this repo).

The agent only writes text: a better-worded draft, a reply to a joiner, a report
summary. Every answer has already been checked by the agent service; here we
record each call in ai_calls and, whenever the agent says no or cannot be
reached, return None so the caller keeps its fixed text. Nothing waits on the
agent and nothing fails because of it.

AGENT_URL unset, or USE_STUB_CLIENTS=true (the default): no calls, fixed text everywhere.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from functools import lru_cache
from typing import Any, Protocol

from sqlalchemy.orm import Session

from ..db import AiCall
from ..settings import get_settings

log = logging.getLogger(__name__)
TIMEOUT = 30  # seconds; Gemini answers in a few


class AgentClient(Protocol):
    def invoke(self, agent: str, data: dict[str, Any]) -> dict[str, Any] | None:
        """The service's answer ({ok, output, scope, reason, ...}), or None if unreachable."""
        ...


class NoAgent:
    def invoke(self, agent: str, data: dict[str, Any]) -> dict[str, Any] | None:
        return None


class HttpAgent:
    """POST {AGENT_URL}/invoke with an OIDC token for the agent's audience."""

    def __init__(self, url: str, audience: str) -> None:
        self.url = url.rstrip("/") + "/invoke"
        self.audience = audience

    def _token(self) -> str:
        import google.auth.transport.requests
        from google.oauth2 import id_token

        return id_token.fetch_id_token(google.auth.transport.requests.Request(), self.audience)

    def invoke(self, agent: str, data: dict[str, Any]) -> dict[str, Any] | None:
        import requests

        try:
            resp = requests.post(
                self.url,
                json={"agent": agent, "input": data},
                headers={"Authorization": f"Bearer {self._token()}"},
                timeout=TIMEOUT,
            )
        except Exception as e:  # noqa: BLE001 - the agent is optional: fall back
            log.warning("agent %s unreachable: %s", agent, type(e).__name__)
            return None
        if resp.status_code != 200:
            log.warning("agent %s answered HTTP %s", agent, resp.status_code)
            return None
        return resp.json()


@lru_cache(maxsize=1)
def get_agent() -> AgentClient:
    settings = get_settings()
    if settings.use_stub_clients or not settings.agent_url:
        return NoAgent()
    return HttpAgent(settings.agent_url, settings.agent_audience or settings.agent_url)


def ask(s: Session, client: AgentClient, agent: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """The agent's checked output, or None (use the fixed text). Logs to ai_calls;
    the input itself is not stored, only its hash."""
    if isinstance(client, NoAgent):
        return None
    start = time.monotonic()
    try:
        answer = client.invoke(agent, data)
    except Exception:  # noqa: BLE001 - never let the agent break a sweep or a report
        log.exception("agent %s call failed", agent)
        answer = None
    ok = bool(answer and answer.get("ok") and isinstance(answer.get("output"), dict))
    digest = hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()
    s.add(
        AiCall(
            agent=agent,
            input_hash=digest,
            output=(answer or {}).get("output")
            if ok
            else {"reason": (answer or {}).get("reason") or "unreachable"},
            scope=(answer or {}).get("scope"),
            valid=ok,
            latency_ms=int((time.monotonic() - start) * 1000),
        )
    )
    return answer["output"] if ok else None
