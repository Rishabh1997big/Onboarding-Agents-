"""Inbound OIDC check (ported from the HR agent's tests/test_oidc.py)."""

from __future__ import annotations

from onboarding_orchestrator.security import oidc
from onboarding_orchestrator.settings import Settings

PROD = Settings(
    oidc_audiences=("https://orch",), allowed_callers=("tasks@p.iam.gserviceaccount.com",)
)


def test_dev_bypass_allows_missing_token():
    ok, reason = oidc.verify_bearer(None, Settings(allow_unauthenticated_dev=True))
    assert ok and "dev" in reason


def test_prod_rejects_missing_token():
    ok, reason = oidc.verify_bearer(None, PROD)
    assert not ok and "no bearer" in reason


def test_prod_rejects_without_audience():
    ok, reason = oidc.verify_bearer("Bearer x", Settings())
    assert not ok and "AUDIENCE" in reason.upper()


def test_bad_token_rejected(monkeypatch):
    def boom(token, audience):
        raise ValueError("bad")

    monkeypatch.setattr(oidc, "_verify_token", boom)
    assert oidc.verify_bearer("Bearer not-a-jwt", PROD) == (
        False,
        "token did not verify for any configured audience",
    )


def test_good_token_from_allowed_caller(monkeypatch):
    claims = {"iss": "https://accounts.google.com", "email": "tasks@p.iam.gserviceaccount.com"}
    monkeypatch.setattr(oidc, "_verify_token", lambda t, a: claims)
    assert oidc.verify_bearer("Bearer good", PROD) == (True, "ok")


def test_other_caller_rejected(monkeypatch):
    claims = {"iss": "https://accounts.google.com", "email": "someone@else.com"}
    monkeypatch.setattr(oidc, "_verify_token", lambda t, a: claims)
    ok, reason = oidc.verify_bearer("Bearer good", PROD)
    assert not ok and "not allowed" in reason


def test_wrong_issuer_rejected(monkeypatch):
    monkeypatch.setattr(oidc, "_verify_token", lambda t, a: {"iss": "https://evil"})
    ok, reason = oidc.verify_bearer("Bearer good", PROD)
    assert not ok and "issuer" in reason
