"""Load and validate config/rules.yaml: escalation, messaging limits, job schedule.

The escalation part (RULE-02..04) becomes ``Catalog.rules``; the messaging part
(RULE-01) fills the matching Settings fields. The schedule is for deploy.sh.
"""

from __future__ import annotations

import os
from datetime import time
from functools import lru_cache
from pathlib import Path
from typing import Self

import yaml
from pydantic import Field, field_validator, model_validator

from .schema import Ladder, LastDaysRule, Rules, _Strict

# orchestrator/src/onboarding_orchestrator/catalog/rules.py -> repo root is parents[4]
_DEFAULT_PATH = Path(__file__).resolve().parents[4] / "config" / "rules.yaml"

_CRON_FIELDS = 5


class QuietHours(_Strict):
    start: time
    end: time

    @model_validator(mode="after")
    def _not_empty(self) -> Self:
        if self.start == self.end:
            raise ValueError("quiet_hours start and end must differ")
        return self


class Messaging(_Strict):
    """RULE-01 for messages to a new joiner, plus dispatch retries."""

    joiner_max_per_day: int = Field(ge=1)
    quiet_hours: QuietHours
    fixed_time_exempt: bool
    reminder_time: time
    dispatch_max_attempts: int = Field(ge=1)


class Reports(_Strict):
    daily: str
    readiness: str
    weekly: str
    monthly: str


class Schedule(_Strict):
    sweep: str
    sync_joiners: str
    reports: Reports

    @model_validator(mode="after")
    def _crons(self) -> Self:
        crons = {
            "sweep": self.sweep,
            "sync_joiners": self.sync_joiners,
            **{f"reports.{k}": v for k, v in self.reports},
        }
        for name, cron in crons.items():
            if len(cron.split()) != _CRON_FIELDS:
                raise ValueError(f"schedule.{name}: a cron needs 5 fields, got {cron!r}")
        return self


class RulesFile(_Strict):
    version: int
    escalation: Ladder
    serious_problem_to: tuple[str, ...]
    last_days_before_joining: LastDaysRule
    messaging: Messaging
    schedule: Schedule

    @field_validator("version")
    @classmethod
    def _known_version(cls, v: int) -> int:
        if v != 1:
            raise ValueError(f"unsupported rules.yaml version {v}")
        return v

    @property
    def task_rules(self) -> Rules:
        """The part every task follows (RULE-02..04), checked against the known roles."""
        return Rules(
            escalation=self.escalation,
            serious_problem_to=self.serious_problem_to,
            last_days_before_joining=self.last_days_before_joining,
        )


def rules_path() -> Path:
    """Path from RULES_PATH, else config/rules.yaml at the repo root."""
    return Path(os.environ.get("RULES_PATH") or _DEFAULT_PATH)


def load_rules(path: Path | str | None = None) -> RulesFile:
    """Read and validate a rules file. Raises pydantic.ValidationError on bad data."""
    p = Path(path) if path is not None else rules_path()
    with p.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)
    rules = RulesFile.model_validate(data)
    rules.task_rules  # noqa: B018 - validate the roles now, not at the first reminder
    return rules


@lru_cache(maxsize=1)
def get_rules() -> RulesFile:
    """The process-wide rules, loaded once."""
    return load_rules()
