"""Check the OIDC token that Cloud Tasks, Cloud Scheduler and Pub/Sub send.

Ported from the HR agent (hr-agent-management/agent/oidc.py). Cloud Run IAM is
necessary but not enough: we also check the token here (issuer Google, audience =
this service, optionally the caller's service account), so a request that
reaches the container without a valid token is rejected.

Rejects by default. Only ALLOW_UNAUTHENTICATED_DEV (local runs, no metadata
server) lets a request through without a token; it must never be on in prod.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import Depends, HTTPException, Request, status

from ..settings import Settings, get_settings

log = logging.getLogger(__name__)

GOOGLE_ISSUERS = {"https://accounts.google.com", "accounts.google.com"}


def _verify_token(token: str, audience: str) -> dict[str, Any]:
    # Imported lazily so the app and its tests start without network access.
    import google.auth.transport.requests
    from google.oauth2 import id_token

    return id_token.verify_oauth2_token(
        token, google.auth.transport.requests.Request(), audience=audience
    )


def verify_bearer(
    authorization: str | None,
    settings: Settings,
    allowed: tuple[str, ...] | None = None,
) -> tuple[bool, str]:
    """Return (ok, reason). `allowed`: caller service accounts (default: the invoker's)."""
    allowed = settings.allowed_callers if allowed is None else allowed
    raw = authorization or ""
    token = raw[7:].strip() if raw[:7].lower() == "bearer " else ""

    if not token:
        if settings.allow_unauthenticated_dev:
            log.warning("request without a token accepted (ALLOW_UNAUTHENTICATED_DEV)")
            return True, "dev-bypass"
        return False, "no bearer token"

    if not settings.oidc_audiences:
        if settings.allow_unauthenticated_dev:
            return True, "dev-bypass (no audience configured)"
        return False, "ORCHESTRATOR_OIDC_AUDIENCE not configured"

    claims: dict[str, Any] | None = None
    for audience in settings.oidc_audiences:
        try:
            claims = _verify_token(token, audience)
            break
        except Exception:  # noqa: BLE001 - try the next audience, then fail
            claims = None
    if not claims:
        return False, "token did not verify for any configured audience"
    if claims.get("iss") not in GOOGLE_ISSUERS:
        return False, f"unexpected issuer {claims.get('iss')!r}"
    if allowed and claims.get("email") not in allowed:
        return False, f"caller {claims.get('email')!r} not allowed"
    return True, "ok"


def require_oidc(request: Request, settings: Settings = Depends(get_settings)) -> None:
    """FastAPI dependency for /jobs/*, /tasks/* and /events."""
    ok, reason = verify_bearer(request.headers.get("Authorization"), settings)
    if not ok:
        log.warning("rejected %s: %s", request.url.path, reason)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "unauthorized")


def require_router_oidc(request: Request, settings: Settings = Depends(get_settings)) -> None:
    """FastAPI dependency for /chat/actions: only the 1:1 router's service account."""
    if not settings.chat_router_callers and not settings.allow_unauthenticated_dev:
        log.warning("rejected %s: CHAT_ROUTER_SERVICE_ACCOUNT not configured", request.url.path)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "unauthorized")
    ok, reason = verify_bearer(
        request.headers.get("Authorization"), settings, settings.chat_router_callers
    )
    if not ok:
        log.warning("rejected %s: %s", request.url.path, reason)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "unauthorized")
