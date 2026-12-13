"""Which database the service connects to (db/session.py: database_url)."""

import pytest
from sqlalchemy import make_url

from onboarding_orchestrator.db import database_url
from onboarding_orchestrator.db.session import LOCAL_DATABASE_URL

VARS = ("DATABASE_URL", "CLOUDSQL_INSTANCE_CONNECTION_NAME", "DB_USER", "DB_NAME", "DB_PASSWORD")


@pytest.fixture
def env(monkeypatch):
    for name in VARS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_local_default(env):
    assert database_url() == LOCAL_DATABASE_URL


def test_database_url_wins(env):
    env.setenv("DATABASE_URL", "postgresql+psycopg://a:b@h/x")
    env.setenv("CLOUDSQL_INSTANCE_CONNECTION_NAME", "p:asia-south1:i")
    assert database_url() == "postgresql+psycopg://a:b@h/x"


def test_cloud_sql_socket(env):
    env.setenv("CLOUDSQL_INSTANCE_CONNECTION_NAME", "proj:asia-south1:onb")
    env.setenv("DB_USER", "onboarding")
    env.setenv("DB_NAME", "onboarding")
    env.setenv("DB_PASSWORD", "p@ss/w:rd#1")  # characters that must be escaped
    url = make_url(database_url())
    assert url.drivername == "postgresql+psycopg"
    assert url.username == "onboarding"
    assert url.password == "p@ss/w:rd#1"
    assert url.database == "onboarding"
    assert url.host is None
    assert url.query["host"] == "/cloudsql/proj:asia-south1:onb"


def test_cloud_sql_needs_a_password(env):
    env.setenv("CLOUDSQL_INSTANCE_CONNECTION_NAME", "proj:asia-south1:onb")
    with pytest.raises(RuntimeError, match="DB_PASSWORD"):
        database_url()
