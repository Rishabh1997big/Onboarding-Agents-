"""Who is using the dashboard and its /api routes (step 5).

The service sits behind Identity-Aware Proxy (DASHBOARD_AUTH=iap): IAP signs in
the user with Google and adds a signed header, X-Goog-IAP-JWT-Assertion. We check
that header here too (issuer IAP, audience IAP_AUDIENCE), so a request that
reaches the container some other way is refused.

Then the email must be on the staff list (the `people` table) or in
DASHBOARD_ADMINS (to let HR in before `people` is filled):

  any staff member          reads everything; decides approvals they are approver of
  HR (HR_ROLES or admins)   also adds and changes joiners, people and task status

ALLOW_UNAUTHENTICATED_DEV lets a request without the header through as an HR
"dev" user (DEV_USER_EMAIL), for local runs only. DASHBOARD_AUTH=oauth (a
sign-in page of our own) is not built: it refuses every request.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import Person, get_session
from ..people.roles import HR_ROLES
from ..settings import Settings, get_settings

log = logging.getLogger(__name__)

IAP_HEADER = "X-Goog-IAP-JWT-Assertion"
IAP_ISSUER = "https://cloud.google.com/iap"
IAP_CERTS = "https://www.gstatic.com/iap/verify/public_key-jwk"


@dataclass(frozen=True)
class Viewer:
    email: str
    name: str
    person_id: int | None
    roles: frozenset[str]
    is_hr: bool
    verified: bool = True  # False only for the local dev bypass

    @property
    def actor(self) -> str:
        """How the audit log names them."""
        return f"dash:{self.email}"


def _verify_iap(token: str, audience: str) -> dict[str, Any]:
    # Imported lazily so the app and its tests start without network access.
    import google.auth.transport.requests
    from google.oauth2 import id_token

    return id_token.verify_token(
        token,
        google.auth.transport.requests.Request(),
        audience=audience,
        certs_url=IAP_CERTS,
    )


def _deny(code: int, reason: str, path: str) -> HTTPException:
    log.warning("dashboard: refused %s: %s", path, reason)
    detail = "sign in required" if code == status.HTTP_401_UNAUTHORIZED else reason
    return HTTPException(code, detail)


def signed_in_email(request: Request, settings: Settings) -> str | None:
    """The verified email, or None for the dev bypass. Raises 401 otherwise."""
    path = request.url.path
    if settings.dashboard_auth != "iap":
        raise _deny(
            status.HTTP_401_UNAUTHORIZED,
            f"DASHBOARD_AUTH={settings.dashboard_auth} not built",
            path,
        )
    token = request.headers.get(IAP_HEADER, "").strip()
    if not token:
        if settings.allow_unauthenticated_dev:
            return None
        raise _deny(status.HTTP_401_UNAUTHORIZED, "no IAP header", path)
    if not settings.iap_audience:
        raise _deny(status.HTTP_401_UNAUTHORIZED, "IAP_AUDIENCE not configured", path)
    try:
        claims = _verify_iap(token, settings.iap_audience)
    except Exception as e:  # noqa: BLE001 - any failure is a refusal
        raise _deny(status.HTTP_401_UNAUTHORIZED, f"IAP token did not verify: {e}", path) from e
    if claims.get("iss") != IAP_ISSUER:
        raise _deny(status.HTTP_401_UNAUTHORIZED, f"issuer {claims.get('iss')!r}", path)
    email = str(claims.get("email") or "").lower()
    if not email:
        raise _deny(status.HTTP_401_UNAUTHORIZED, "no email in the IAP token", path)
    return email


def get_viewer(
    request: Request,
    s: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Viewer:
    """FastAPI dependency: the signed-in staff member, or 401 / 403."""
    email = signed_in_email(request, settings)
    if email is None:
        dev = settings.dev_user_email or "dev@localhost"
        return Viewer(dev, "Dev user", None, frozenset(), is_hr=True, verified=False)
    person = s.scalar(select(Person).where(func.lower(Person.email) == email).order_by(Person.id))
    admin = email in settings.dashboard_admins
    if person is None and not admin:
        raise _deny(
            status.HTTP_403_FORBIDDEN, f"{email} is not on the staff list", request.url.path
        )
    roles = frozenset(person.roles or []) if person else frozenset()
    return Viewer(
        email,
        person.name if person else email,
        person.id if person else None,
        roles,
        is_hr=admin or bool(roles & HR_ROLES),
    )


def require_hr(viewer: Viewer = Depends(get_viewer)) -> Viewer:
    """FastAPI dependency for changes: HR only."""
    if not viewer.is_hr:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only HR can change this")
    return viewer
