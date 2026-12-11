"""Load and validate the task catalog."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml

from .schema import Catalog

# orchestrator/src/onboarding_orchestrator/catalog/loader.py -> repo root is parents[4]
_DEFAULT_PATH = Path(__file__).resolve().parents[4] / "config" / "tasks.yaml"


def catalog_path() -> Path:
    """Path from TASK_CATALOG_PATH, else config/tasks.yaml at the repo root."""
    return Path(os.environ.get("TASK_CATALOG_PATH", _DEFAULT_PATH))


def load_catalog(path: Path | str | None = None) -> Catalog:
    """Read and validate a catalog file. Raises pydantic.ValidationError on bad data."""
    p = Path(path) if path is not None else catalog_path()
    with p.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return Catalog.model_validate(data)


@lru_cache(maxsize=1)
def get_catalog() -> Catalog:
    """The process-wide catalog, loaded once."""
    return load_catalog()
