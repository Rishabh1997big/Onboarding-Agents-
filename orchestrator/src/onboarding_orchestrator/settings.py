"""Runtime settings, read once from the environment (names match .env.example).

Defaults are safe: the agent acts on nothing, sends nothing, and an inbound job
call without a valid OIDC token is rejected.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import time
from functools import lru_cache


def _bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _list(name: str) -> tuple[str, ...]:
    return tuple(x.strip() for x in os.environ.get(name, "").split(",") if x.strip())


def _time(name: str, default: str) -> time:
    return time.fromisoformat(os.environ.get(name, "").strip() or default)


@dataclass(frozen=True)
class Settings:
    # Safety flags (docs/ARCHITECTURE.md section 4)
    enabled: bool = False  # ONBOARDING_ENABLED: off = record state only
    send_enabled: bool = False  # ONBOARDING_SEND_ENABLED: off = shadow mode
    pilot_allowlist: tuple[str, ...] = ()  # lower-case emails; "*" = everyone

    # Messaging rules (RULE-01) and retries
    joiner_max_per_day: int = 3
    quiet_start: time = time(20, 0)
    quiet_end: time = time(9, 0)
    max_attempts: int = 5

    # Inbound auth: Cloud Tasks / Scheduler / Pub/Sub send an OIDC token
    oidc_audiences: tuple[str, ...] = ()
    allowed_callers: tuple[str, ...] = ()  # service-account emails; empty = any Google SA
    allow_unauthenticated_dev: bool = False  # local only, never in production

    use_stub_clients: bool = True

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            enabled=_bool("ONBOARDING_ENABLED"),
            send_enabled=_bool("ONBOARDING_SEND_ENABLED"),
            pilot_allowlist=tuple(e.lower() for e in _list("ONBOARDING_PILOT_ALLOWLIST")),
            joiner_max_per_day=int(os.environ.get("JOINER_MAX_MESSAGES_PER_DAY") or 3),
            quiet_start=_time("QUIET_HOURS_START", "20:00"),
            quiet_end=_time("QUIET_HOURS_END", "09:00"),
            max_attempts=int(os.environ.get("DISPATCH_MAX_ATTEMPTS") or 5),
            oidc_audiences=_list("ORCHESTRATOR_OIDC_AUDIENCE"),
            allowed_callers=_list("INVOKER_SERVICE_ACCOUNT"),
            allow_unauthenticated_dev=_bool("ALLOW_UNAUTHENTICATED_DEV"),
            use_stub_clients=_bool("USE_STUB_CLIENTS", default=True),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """FastAPI dependency; tests override it with their own Settings."""
    return Settings.from_env()
