"""Cloud Tasks: call one orchestrator route at an exact time.

Task names are unique, so scheduling the same name twice is a no-op (Cloud Tasks
returns ALREADY_EXISTS). The real client comes with deploy; it will attach an
OIDC token for INVOKER_SERVICE_ACCOUNT, which the route checks.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from typing import Protocol

from ..settings import get_settings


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


@lru_cache(maxsize=1)
def get_task_queue() -> TaskQueue:
    """FastAPI dependency."""
    if get_settings().use_stub_clients:
        return StubTaskQueue()
    raise RuntimeError("the real Cloud Tasks client is not built yet; set USE_STUB_CLIENTS=true")
