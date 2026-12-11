"""Engine and sessions. DATABASE_URL picks the database; the default is the
local docker-compose Postgres (docker compose up -d db)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

LOCAL_DATABASE_URL = "postgresql+psycopg://onboarding:onboarding@127.0.0.1:5434/onboarding"


def database_url() -> str:
    return os.environ.get("DATABASE_URL") or LOCAL_DATABASE_URL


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
