from fastapi.testclient import TestClient

from onboarding_orchestrator.main import app

client = TestClient(app)


def test_healthz():
    assert client.get("/healthz").json() == {"status": "ok"}


def test_catalog_page_and_json():
    assert client.get("/").status_code == 200
    assert len(client.get("/api/tasks").json()) == 67
    assert client.get("/api/tasks/onb-017").json()["timing"]["time"] == "09:30"
    assert client.get("/api/tasks/ONB-999").status_code == 404


def test_preview_defaults_match_tracker_dashboard():
    s = client.get("/api/preview").json()["summary"]
    assert (s["applicable"], s["overdue"]) == (57, 5)
    page = client.get("/preview")
    assert page.status_code == 200
    assert "Inform Pratishtha + Shweta" in page.text


def test_preview_vts_joiner():
    tasks = client.get("/api/preview", params={"vts": "true", "work_mode": "wfh"}).json()["tasks"]
    okta = next(t for t in tasks if t["code"] == "ONB-018")
    assert okta["applicable"] and okta["due_on"] == "2027-01-04"


def test_preview_rejects_bad_input():
    assert client.get("/api/preview", params={"senior": "maybe"}).status_code == 422
    assert client.get("/preview", params={"offer": "2027-02-01"}).status_code == 422
