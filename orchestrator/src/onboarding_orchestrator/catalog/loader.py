"""Load and validate the task catalog (config/tasks.yaml + the rules in config/rules.yaml)."""

from __future__ import annotations

import hashlib
import os
from functools import lru_cache
from pathlib import Path

import yaml

from .rules import RulesFile, get_rules, load_rules, rules_path
from .schema import Catalog

# orchestrator/src/onboarding_orchestrator/catalog/loader.py -> repo root is parents[4]
_DEFAULT_PATH = Path(__file__).resolve().parents[4] / "config" / "tasks.yaml"


def catalog_path() -> Path:
    """Path from TASK_CATALOG_PATH, else config/tasks.yaml at the repo root."""
    return Path(os.environ.get("TASK_CATALOG_PATH", _DEFAULT_PATH))


def load_catalog(path: Path | str | None = None, rules: RulesFile | None = None) -> Catalog:
    """Read and validate a catalog file with its rules (default: config/rules.yaml).

    Raises pydantic.ValidationError on bad data.
    """
    p = Path(path) if path is not None else catalog_path()
    with p.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if "rules" in data:
        raise ValueError(f"{p.name}: the rules moved to config/rules.yaml; remove `rules:` here")
    rules = rules if rules is not None else load_rules()
    return Catalog.model_validate({**data, "rules": rules.task_rules})


@lru_cache(maxsize=1)
def get_catalog() -> Catalog:
    """The process-wide catalog, loaded once."""
    return load_catalog(rules=get_rules())


@lru_cache(maxsize=1)
def catalog_version() -> str:
    """Short fingerprint of the catalog and its rules, stored on each task instance."""
    h = hashlib.sha256(catalog_path().read_bytes())
    h.update(rules_path().read_bytes())
    return h.hexdigest()[:12]
