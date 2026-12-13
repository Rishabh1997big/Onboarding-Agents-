"""Dashboard sign-in (security/dashboard.py) for real: IAP header, staff list, HR."""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from onboarding_orchestrator.db import Person, get_db, get_session
from onboarding_orchestrator.joiners.api import get_planner
from onboarding_orchestrator.main import app
from onboarding_orchestrator.security import dashboard
from onboarding_orchestrator.settings import Settings, get_settings

from .test_approvals import approval, joiner, pratishtha  # noqa: F401 - fixtures
from .test_joiners_api import EXAMPLE, TODAY

pytestmark = pytest.mark.real_auth

AUD = "/projects/123/global/backendServices/456"
LIVE = Settings(iap_audience=AUD, dashboard_admins=("boss@bigsteptech.com",))
TOKENS = {
    "t-staff": {"iss": dashboard.IAP_ISSUER, "email": "akash@bigsteptech.com"},
    "t-hr": {"iss": dashboard.IAP_ISSUER, "email": "Pratishtha@BigStepTech.com"},
    "t-admin": {"iss": dashboard.IAP_ISSUER, "email": "boss@bigsteptech.com"},
    "t-stranger": {"iss": dashboard.IAP_ISSUER, "email": "someone@gmail.com"},
    "t-wrong-issuer": {"iss": "https://accounts.google.com", "email": "akash@bigsteptech.com"},
}
READ_ROUTES = ["/", "/preview", "/api/tasks", "/api/joiners", "/api/people", "/api/approvals"]


@pytest.fixture
def settings() -> dict:
    return {"value": LIVE}


@pytest.fixture
def client(db, planner, settings, monkeypatch):
    def verify(token, audience):
        assert audience == AUD
        if token not in TOKENS:
            raise ValueError("bad signature")
        return TOKENS[token]

    monkeypatch.setattr(dashboard, "_verify_iap", verify)
    db.add(Person(name="Akash", email="akash@bigsteptech.com", roles=["akash"]))
    db.flush()
    app.dependency_overrides.update(
        {
            get_session: lambda: db,
            get_db: lambda: db,
            get_planner: lambda: planner,
            get_settings: lambda: settings["value"],
        }
    )
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def as_(token: str) -> dict[str, str]:
    return {dashboard.IAP_HEADER: token}


@pytest.mark.parametrize("path", READ_ROUTES)
def test_nothing_without_sign_in(client, path):
    assert client.get(path).status_code == 401


def test_health_and_machine_routes_keep_their_own_auth(client):
    assert client.get("/healthz").status_code == 200
    assert client.post("/jobs/sweep", headers=as_("t-hr")).status_code == 401  # OIDC, not IAP


@pytest.mark.parametrize("token", ["t-wrong-issuer", "forged"])
def test_bad_tokens_are_refused(client, token):
    assert client.get("/api/joiners", headers=as_(token)).status_code == 401


def test_staff_read_but_only_hr_changes(client, pratishtha):  # noqa: F811
    assert client.get("/api/joiners", headers=as_("t-staff")).status_code == 200
    r = client.post("/api/joiners", json=EXAMPLE, params=TODAY, headers=as_("t-staff"))
    assert (r.status_code, r.json()["detail"]) == (403, "only HR can change this")
    r = client.post("/api/joiners", json=EXAMPLE, params=TODAY, headers=as_("t-hr"))
    assert r.status_code == 201
    jid = r.json()["joiner"]["id"]
    trail = client.get(f"/api/joiners/{jid}/audit", headers=as_("t-staff")).json()
    assert trail[0]["actor"] == "dash:pratishtha@bigsteptech.com"


def test_people_outside_the_staff_list_are_refused(client):
    r = client.get("/api/joiners", headers=as_("t-stranger"))
    assert (r.status_code, r.json()["detail"]) == (
        403,
        "someone@gmail.com is not on the staff list",
    )


def test_admins_get_in_before_people_is_filled(client):
    me = client.get("/api/me", headers=as_("t-admin")).json()
    assert (me["email"], me["is_hr"], me["person_id"]) == ("boss@bigsteptech.com", True, None)
    assert client.get("/api/me", headers=as_("t-staff")).json()["is_hr"] is False


def test_only_the_approver_decides_from_the_dashboard(client, approval):  # noqa: F811
    url = f"/api/approvals/{approval.id}/decision"
    r = client.post(url, json={"decision": "approve"}, headers=as_("t-staff"))
    assert (r.status_code, r.json()["detail"]) == (403, "Only pratishtha can decide on this.")
    r = client.post(url, json={"decision": "approve"}, headers=as_("t-hr"))
    assert (r.status_code, r.json()["approval"]["decided_by"]) == (200, "Pratishtha")


def test_missing_audience_refuses_everyone(client, settings):
    settings["value"] = replace(LIVE, iap_audience="")
    assert client.get("/api/joiners", headers=as_("t-hr")).status_code == 401


def test_oauth_mode_is_not_built_so_it_refuses(client, settings):
    settings["value"] = replace(LIVE, dashboard_auth="oauth", allow_unauthenticated_dev=True)
    assert client.get("/api/joiners").status_code == 401


def test_local_dev_bypass_is_hr(client, settings):
    settings["value"] = replace(LIVE, allow_unauthenticated_dev=True, dev_user_email="me@x.com")
    me = client.get("/api/me").json()
    assert (me["email"], me["is_hr"]) == ("me@x.com", True)
    r = client.post("/api/joiners", json=EXAMPLE, params=TODAY)
    assert r.status_code == 201
