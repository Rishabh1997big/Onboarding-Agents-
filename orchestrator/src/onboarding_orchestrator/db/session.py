"""Engine and sessions.

The database, in order:
1. DATABASE_URL, when set (local development, tests);
2. Cloud SQL over its Unix socket, when CLOUDSQL_INSTANCE_CONNECTION_NAME is set
   (Cloud Run): DB_USER, DB_NAME and DB_PASSWORD (from Secret Manager);
3. the local docker-compose Postgres (docker compose up -d db).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import URL, Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

LOCAL_DATABASE_URL = "postgresql+psycopg://onboarding:onboarding@127.0.0.1:5434/onboarding"


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


def database_url() -> str:
    if url := _env("DATABASE_URL"):
        return url
    if instance := _env("CLOUDSQL_INSTANCE_CONNECTION_NAME"):
        password = os.environ.get("DB_PASSWORD", "")
        if not password:
            raise RuntimeError("CLOUDSQL_INSTANCE_CONNECTION_NAME is set but DB_PASSWORD is not")
        return URL.create(
            "postgresql+psycopg",
            username=_env("DB_USER", "onboarding"),
            password=password,
            database=_env("DB_NAME", "onboarding"),
            query={"host": f"/cloudsql/{instance}"},
        ).render_as_string(hide_password=False)
    return LOCAL_DATABASE_URL


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    return create_engine(database_url(), pool_pre_ping=True)


@lru_cache(maxsize=1)
def _factory() -> sessionmaker[Session]:
    return sessionmaker(get_engine(), expire_on_commit=False)


def get_session() -> Iterator[Session]:
    """FastAPI dependency: one transaction per request, committed only on success."""
    with _factory().begin() as session:
        yield session


def get_db() -> Iterator[Session]:
    """FastAPI dependency for code that commits in steps itself (the dispatcher).
    Anything not committed is rolled back when the request ends."""
    with _factory()() as session:
        yield session
