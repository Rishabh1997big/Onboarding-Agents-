"""onboarding-agent: a private Cloud Run service only the orchestrator calls.

POST /invoke  {"agent": "drafter" | "reply" | "summarizer", "input": {...}}
              -> {"ok", "agent", "output", "scope", "reason", "attempts"}
GET  /healthz

ok=false means "use your fixed text" (bad input, the model failed or its answer
failed a check twice). The answer is always 200 with ok true or false, except a
caller that is not the orchestrator (401) and a request that is not JSON (422).

Settings (env):
  GEMINI_MODEL                  Gemini model on Vertex (default gemini-3.5-flash-lite)
  GOOGLE_GENAI_USE_VERTEXAI     TRUE; plus GOOGLE_CLOUD_PROJECT, GOOGLE_CLOUD_LOCATION
  MODEL_STUB                    true: no model, give the input back (local runs)
  AGENT_OIDC_AUDIENCE           this service's URL (the token's audience)
  ORCHESTRATOR_SERVICE_ACCOUNT  the only caller allowed
  ALLOW_UNAUTHENTICATED_DEV     local only: no token needed
Logs say which agent, scope, ok and how long; never the message text.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from functools import lru_cache

from fastapi import Depends, FastAPI, HTTPException, Request, status

from .agents import run
from .model import AdkModel, FakeModel, Model, echo
from .schemas import InvokeRequest, InvokeResponse

log = logging.getLogger("onboarding-agent")
GOOGLE_ISSUERS = {"https://accounts.google.com", "accounts.google.com"}


def _bool(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def _list(name: str) -> tuple[str, ...]:
    return tuple(x.strip() for x in os.environ.get(name, "").split(",") if x.strip())


@dataclass(frozen=True)
class Settings:
    model_id: str = "gemini-3.5-flash-lite"
    model_stub: bool = False
    audiences: tuple[str, ...] = ()
    callers: tuple[str, ...] = ()
    allow_unauthenticated_dev: bool = False

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            model_id=os.environ.get("GEMINI_MODEL", "").strip() or "gemini-3.5-flash-lite",
            model_stub=_bool("MODEL_STUB"),
            audiences=_list("AGENT_OIDC_AUDIENCE"),
            callers=_list("ORCHESTRATOR_SERVICE_ACCOUNT"),
            allow_unauthenticated_dev=_bool("ALLOW_UNAUTHENTICATED_DEV"),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings.from_env()


@lru_cache(maxsize=1)
def get_model() -> Model:
    settings = get_settings()
    return FakeModel(echo) if settings.model_stub else AdkModel(settings.model_id)


def _verify(token: str, audience: str) -> dict:
    import google.auth.transport.requests
    from google.oauth2 import id_token

    return id_token.verify_oauth2_token(
        token, google.auth.transport.requests.Request(), audience=audience
    )


def require_orchestrator(request: Request, settings: Settings = Depends(get_settings)) -> None:
    """Only the orchestrator's service account, with a Google-signed OIDC token for us."""
    raw = request.headers.get("Authorization", "")
    token = raw[7:].strip() if raw[:7].lower() == "bearer " else ""
    if not token and settings.allow_unauthenticated_dev:
        return
    claims = None
    if token and settings.callers:
        for aud in settings.audiences:
            try:
                claims = _verify(token, aud)
                break
            except Exception:  # noqa: BLE001 - try the next audience, then refuse
                claims = None
    ok = (
        claims is not None
        and claims.get("iss") in GOOGLE_ISSUERS
        and claims.get("email") in settings.callers
        and claims.get("email_verified", True)
    )
    if not ok:
        log.warning("refused /invoke: caller not verified")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "unauthorized")


app = FastAPI(title="onboarding-agent", version="0.1.0")


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/invoke", dependencies=[Depends(require_orchestrator)])
async def invoke(body: InvokeRequest, model: Model = Depends(get_model)) -> InvokeResponse:
    r = await run(model, body.agent, body.input)
    log.info(
        "agent=%s ok=%s scope=%s attempts=%s ms=%s reason=%s",
        body.agent,
        r.ok,
        r.scope,
        r.attempts,
        r.latency_ms,
        r.reason,
    )
    return InvokeResponse(
        ok=r.ok,
        agent=body.agent,
        output=r.output,
        scope=r.scope,
        reason=r.reason,
        attempts=r.attempts,
    )
