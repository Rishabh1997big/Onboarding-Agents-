"""Cloud Tasks: call one orchestrator route at an exact time.

Task names are unique, so scheduling the same name twice is a no-op (Cloud Tasks
returns ALREADY_EXISTS). Each task carries an OIDC token for
INVOKER_SERVICE_ACCOUNT, which the route checks (security/oidc.py). The running
service account needs roles/cloudtasks.enqueuer and roles/iam.serviceAccountUser on
the invoker account.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from typing import Protocol

from ..settings import Settings, get_settings

API = "https://cloudtasks.googleapis.com/v2"


class TaskQueue(Protocol):
    def schedule(self, name: str, path: str, at: datetime) -> bool:
        """Create a task that POSTs to `path` at `at`. False if `name` already exists."""
        ...


@dataclass
class StubTaskQueue:
    tasks: dict[str, tuple[str, datetime]] = field(default_factory=dict)

    def schedule(self, name: str, path: str, at: datetime) -> bool:
        if name in self.tasks:
            return False
        self.tasks[name] = (path, at)
        return True


class CloudTasksQueue:
    def __init__(self, session, settings: Settings) -> None:
        self.session = session
        self.parent = (
            f"projects/{settings.gcp_project}/locations/{settings.tasks_location}"
            f"/queues/{settings.tasks_queue}"
        )
        self.base_url = settings.orchestrator_url.rstrip("/")
        self.invoker = settings.allowed_callers[0]
        self.audience = settings.oidc_audiences[0] if settings.oidc_audiences else self.base_url

    def body(self, name: str, path: str, at: datetime) -> dict:
        when = at.astimezone(UTC).isoformat().replace("+00:00", "Z")
        return {
            "task": {
                "name": f"{self.parent}/tasks/{name}",
                "scheduleTime": when,
                "httpRequest": {
                    "httpMethod": "POST",
                    "url": self.base_url + path,
                    "oidcToken": {
                        "serviceAccountEmail": self.invoker,
                        "audience": self.audience,
                    },
                },
            }
        }

    def schedule(self, name: str, path: str, at: datetime) -> bool:
        resp = self.session.request(
            "POST", f"{API}/{self.parent}/tasks", json=self.body(name, path, at), timeout=30
        )
        if resp.status_code == 409:
            return False
        resp.raise_for_status()  # anything else: the job fails and Cloud Scheduler retries
        return True


@lru_cache(maxsize=1)
def get_task_queue() -> TaskQueue:
    """FastAPI dependency."""
    settings = get_settings()
    if settings.use_stub_clients:
        return StubTaskQueue()
    from . import google_auth as ga

    settings.require("gcp_project", "orchestrator_url", "allowed_callers")
    return CloudTasksQueue(ga.session(ga.default_credentials()), settings)
