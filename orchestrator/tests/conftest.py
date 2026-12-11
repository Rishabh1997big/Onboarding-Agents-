"""Shared fixtures. Database tests use a real PostgreSQL (docker compose up -d db).

TEST_DATABASE_URL picks the server; the default is the local docker-compose one.
The tests create `onboarding_test`, rebuild it with the Alembic migrations, and
roll back each test. Without a server they are skipped, unless REQUIRE_DB=1
(set in CI) turns that into a failure.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, create_engine, make_url, text
from sqlalchemy.orm import Session

from onboarding_orchestrator.catalog import catalog_version, get_catalog
from onboarding_orchestrator.engine import WorkCalendar
from onboarding_orchestrator.joiners.service import Planner
from onboarding_orchestrator.main import app
from onboarding_orchestrator.security import Viewer, get_viewer

TEST_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://onboarding:onboarding@127.0.0.1:5434/onboarding_test",
)
ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


def alembic_config(conn: Connection) -> Config:
    cfg = Config(str(ALEMBIC_INI))
    cfg.attributes["connection"] = conn
    return cfg


def _ensure_database(url: str) -> None:
    u = make_url(url)
    admin = u.set(drivername="postgresql", database="postgres").render_as_string(
        hide_password=False
    )
    with psycopg.connect(admin, autocommit=True, connect_timeout=3) as c:
        if not c.execute("select 1 from pg_database where datname = %s", (u.database,)).fetchone():
            c.execute(f'create database "{u.database}"')


@pytest.fixture(scope="session")
def db_engine():
    try:
        _ensure_database(TEST_URL)
    except psycopg.OperationalError as e:
        if os.environ.get("REQUIRE_DB") == "1":
            raise
        pytest.skip(f"no test PostgreSQL ({e.__class__.__name__}); run: docker compose up -d db")
    engine = create_engine(TEST_URL)
    with engine.begin() as conn:
        conn.execute(text("drop schema public cascade; create schema public"))
        command.upgrade(alembic_config(conn), "head")
    yield engine
    engine.dispose()


@pytest.fixture
def db(db_engine) -> Iterator[Session]:
    """A session whose work is rolled back after the test, commits included."""
    with db_engine.connect() as conn:
        outer = conn.begin()
        session = Session(bind=conn, join_transaction_mode="create_savepoint")
        try:
            yield session
        finally:
            session.close()
            outer.rollback()


@pytest.fixture
def planner() -> Planner:
    """The real catalog with no holidays, matching the tracker's example."""
    return Planner(get_catalog(), catalog_version(), WorkCalendar())


HR_VIEWER = Viewer("hr@bigsteptech.com", "HR Tester", None, frozenset(), is_hr=True, verified=False)


@pytest.fixture(autouse=True)
def signed_in(request):
    """Dashboard routes see a signed-in HR user, unless the test is marked real_auth
    (then security/dashboard.py runs for real)."""
    if request.node.get_closest_marker("real_auth"):
        yield
        return
    app.dependency_overrides[get_viewer] = lambda: HR_VIEWER
    yield
    app.dependency_overrides.pop(get_viewer, None)
