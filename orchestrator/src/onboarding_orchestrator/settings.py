"""Runtime settings, read once from the environment (names match .env.example).

Defaults are safe: the agent acts on nothing, sends nothing, and an inbound job
call without a valid OIDC token is rejected.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import time
from functools import lru_cache

from .catalog.rules import get_rules

log = logging.getLogger(__name__)

# RULE-01 values that used to come from the environment; config/rules.yaml sets them now.
_MOVED_TO_RULES = (
    "JOINER_MAX_MESSAGES_PER_DAY",
    "QUIET_HOURS_START",
    "QUIET_HOURS_END",
    "DISPATCH_MAX_ATTEMPTS",
    "FIXED_TIME_EXEMPT",
    "REMINDER_TIME",
)


def _bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _list(name: str) -> tuple[str, ...]:
    return tuple(x.strip() for x in os.environ.get(name, "").split(",") if x.strip())


def _prefixed(prefix: str) -> tuple[tuple[str, str], ...]:
    """(lower-case rest of the name, value) for each set PREFIX_* variable."""
    return tuple(
        (k.removeprefix(prefix).lower(), v.strip())
        for k, v in sorted(os.environ.items())
        if k.startswith(prefix) and v.strip()
    )


@dataclass(frozen=True)
class Settings:
    # Safety flags (docs/ARCHITECTURE.md section 4)
    enabled: bool = False  # ONBOARDING_ENABLED: off = record state only
    send_enabled: bool = False  # ONBOARDING_SEND_ENABLED: off = shadow mode
    pilot_allowlist: tuple[str, ...] = ()  # lower-case emails; "*" = everyone

    # Messaging rules (RULE-01) and retries: from config/rules.yaml `messaging`.
    # The defaults here are for tests that build Settings directly.
    joiner_max_per_day: int = 3
    quiet_start: time = time(20, 0)
    quiet_end: time = time(9, 0)
    max_attempts: int = 5
    # Fixed-time day-one steps (10:00 welcome ...) skip quiet hours and the daily
    # cap. config/rules.yaml turns this on (HR, 2026-12-15); off is the safe default.
    fixed_time_exempt: bool = False
    # Day-based reminders (due today, 1 day late...) are queued from this time (IST).
    reminder_time: time = time(10, 0)
    # Fixed staff from EMAIL_<ROLE> (e.g. EMAIL_PRATISHTHA), used when the people
    # table has nobody with that role. Pairs of (role, email).
    staff_emails: tuple[tuple[str, str], ...] = ()

    # Inbound auth: Cloud Tasks / Scheduler / Pub/Sub send an OIDC token
    oidc_audiences: tuple[str, ...] = ()
    allowed_callers: tuple[str, ...] = ()  # service-account emails; empty = any Google SA
    allow_unauthenticated_dev: bool = False  # local only, never in production

    use_stub_clients: bool = True

    # Real clients (USE_STUB_CLIENTS=false); see clients/google_auth.py
    gcp_project: str = ""  # GOOGLE_CLOUD_PROJECT
    tasks_location: str = "asia-south1"  # CLOUD_TASKS_LOCATION
    tasks_queue: str = "onboarding"  # CLOUD_TASKS_QUEUE
    orchestrator_url: str = ""  # ORCHESTRATOR_URL: Cloud Tasks call this service here
    workspace_sa: str = ""  # WORKSPACE_SERVICE_ACCOUNT_EMAIL: domain-wide delegation
    mail_from: str = ""  # WORKSPACE_IMPERSONATE_USER: the HR mailbox mail comes from
    mail_from_name: str = "BigStep HR"  # MAIL_FROM_NAME
    workspace_admin: str = ""  # WORKSPACE_ADMIN_USER: Directory updates act as this admin
    chat_app_sa: str = ""  # CHAT_APP_SA: the HR Assistant Chat app's service account

    # Shared Chat app and the 1:1 router (docs/ARCHITECTURE.md, /chat/actions)
    chat_router_url: str = ""  # CHAT_ROUTER_URL: the router's /chat; card buttons point here
    chat_router_callers: tuple[str, ...] = ()  # CHAT_ROUTER_SERVICE_ACCOUNT: who may call us
    chat_app_id: str = "onboarding"  # CHAT_APP_ID: buttons carry app=<this>

    # Where the agent's actions write (config/tasks.yaml `actions`)
    dashboard_url: str = ""  # DASHBOARD_URL: linked from messages to HR

    # The agent service (clients/agent.py); unset = fixed texts only
    agent_url: str = ""  # AGENT_URL: the onboarding-agent Cloud Run URL
    agent_audience: str = ""  # AGENT_OIDC_AUDIENCE: its OIDC audience (default AGENT_URL)

    # Dashboard sign-in (security/dashboard.py)
    dashboard_auth: str = "iap"  # DASHBOARD_AUTH: iap (oauth is not built)
    iap_audience: str = ""  # IAP_AUDIENCE: see .env.example
    dashboard_admins: tuple[str, ...] = ()  # DASHBOARD_ADMINS: HR before `people` is filled
    dev_user_email: str = ""  # DEV_USER_EMAIL: who the local dev bypass acts as
    chat_spaces: tuple[tuple[str, str], ...] = ()  # CHAT_SPACE_<KEY>=spaces/...
    sheets: tuple[tuple[str, str], ...] = ()  # SHEET_<KEY>_ID=<spreadsheet id>
    background_check_folder: str = ""  # DRIVE_BACKGROUND_CHECK_FOLDER_ID

    # HRMS internal API (clients/hrms.py); unset = hrms actions wait and say so
    hrms_base_url: str = ""  # HRMS_BASE_URL
    hrms_key: str = ""  # HRMS_ONBOARDING_KEY, from Secret Manager (HRMS_KEY_SECRET)
    hrms_key_header: str = "X-Internal-Key"  # HRMS_KEY_HEADER: to confirm (OA-12)

    def space(self, key: str) -> str | None:
        return dict(self.chat_spaces).get(key)

    def sheet(self, key: str) -> str | None:
        return dict(self.sheets).get(key)

    def require(self, *names: str) -> None:
        """Fail at start-up, naming what is missing, rather than at the first send."""
        missing = [n for n in names if not getattr(self, n)]
        if missing:
            raise RuntimeError("USE_STUB_CLIENTS=false needs these settings: " + ", ".join(missing))

    @classmethod
    def from_env(cls) -> Settings:
        moved = [n for n in _MOVED_TO_RULES if os.environ.get(n, "").strip()]
        if moved:
            log.warning(
                "ignored %s: these rules are now set in config/rules.yaml (messaging)",
                ", ".join(moved),
            )
        m = get_rules().messaging
        return cls(
            enabled=_bool("ONBOARDING_ENABLED"),
            send_enabled=_bool("ONBOARDING_SEND_ENABLED"),
            pilot_allowlist=tuple(e.lower() for e in _list("ONBOARDING_PILOT_ALLOWLIST")),
            joiner_max_per_day=m.joiner_max_per_day,
            quiet_start=m.quiet_hours.start,
            quiet_end=m.quiet_hours.end,
            max_attempts=m.dispatch_max_attempts,
            fixed_time_exempt=m.fixed_time_exempt,
            reminder_time=m.reminder_time,
            staff_emails=_prefixed("EMAIL_"),
            oidc_audiences=_list("ORCHESTRATOR_OIDC_AUDIENCE"),
            allowed_callers=_list("INVOKER_SERVICE_ACCOUNT"),
            allow_unauthenticated_dev=_bool("ALLOW_UNAUTHENTICATED_DEV"),
            use_stub_clients=_bool("USE_STUB_CLIENTS", default=True),
            gcp_project=os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip(),
            tasks_location=os.environ.get("CLOUD_TASKS_LOCATION", "").strip() or "asia-south1",
            tasks_queue=os.environ.get("CLOUD_TASKS_QUEUE", "").strip() or "onboarding",
            orchestrator_url=os.environ.get("ORCHESTRATOR_URL", "").strip(),
            workspace_sa=os.environ.get("WORKSPACE_SERVICE_ACCOUNT_EMAIL", "").strip(),
            mail_from=os.environ.get("WORKSPACE_IMPERSONATE_USER", "").strip(),
            mail_from_name=os.environ.get("MAIL_FROM_NAME", "").strip() or "BigStep HR",
            workspace_admin=os.environ.get("WORKSPACE_ADMIN_USER", "").strip(),
            chat_app_sa=os.environ.get("CHAT_APP_SA", "").strip(),
            chat_router_url=os.environ.get("CHAT_ROUTER_URL", "").strip(),
            chat_router_callers=_list("CHAT_ROUTER_SERVICE_ACCOUNT"),
            chat_app_id=os.environ.get("CHAT_APP_ID", "").strip() or "onboarding",
            dashboard_url=os.environ.get("DASHBOARD_URL", "").strip(),
            agent_url=os.environ.get("AGENT_URL", "").strip(),
            agent_audience=os.environ.get("AGENT_OIDC_AUDIENCE", "").strip(),
            dashboard_auth=(os.environ.get("DASHBOARD_AUTH", "").strip() or "iap").lower(),
            iap_audience=os.environ.get("IAP_AUDIENCE", "").strip(),
            dashboard_admins=tuple(e.lower() for e in _list("DASHBOARD_ADMINS")),
            dev_user_email=os.environ.get("DEV_USER_EMAIL", "").strip().lower(),
            chat_spaces=_prefixed("CHAT_SPACE_"),
            sheets=tuple(
                (k.removesuffix("_id"), v) for k, v in _prefixed("SHEET_") if k.endswith("_id")
            ),
            background_check_folder=os.environ.get("DRIVE_BACKGROUND_CHECK_FOLDER_ID", "").strip(),
            hrms_base_url=os.environ.get("HRMS_BASE_URL", "").strip().rstrip("/"),
            hrms_key=os.environ.get("HRMS_ONBOARDING_KEY", "").strip(),
            hrms_key_header=os.environ.get("HRMS_KEY_HEADER", "").strip() or "X-Internal-Key",
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """FastAPI dependency; tests override it with their own Settings."""
    return Settings.from_env()
