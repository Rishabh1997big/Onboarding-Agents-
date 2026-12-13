"""config/rules.yaml: escalation, messaging limits (RULE-01) and the job schedule."""

from datetime import time
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from onboarding_orchestrator.catalog import catalog_path, load_catalog, load_rules, rules_path
from onboarding_orchestrator.settings import Settings


@pytest.fixture(scope="module")
def raw() -> dict:
    return yaml.safe_load(rules_path().read_text(encoding="utf-8"))


def _write(tmp_path: Path, data: dict, name: str = "rules.yaml") -> Path:
    p = tmp_path / name
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return p


def test_repo_rules_load():
    r = load_rules()
    assert r.messaging.joiner_max_per_day == 3
    assert r.messaging.quiet_hours.start == time(20, 0)
    assert r.messaging.quiet_hours.end == time(9, 0)
    assert r.messaging.reminder_time == time(10, 0)
    assert r.messaging.fixed_time_exempt is False
    assert r.messaging.dispatch_max_attempts == 5
    assert r.schedule.reports.daily == "30 9 * * 1-5"
    assert r.schedule.reports.readiness == "0 17 * * 1-5"


def test_catalog_takes_its_rules_from_rules_yaml():
    assert load_catalog().rules == load_rules().task_rules


def test_settings_read_messaging_rules(monkeypatch):
    monkeypatch.setenv("QUIET_HOURS_START", "22:00")  # old variable: ignored
    s = Settings.from_env()
    assert (s.quiet_start, s.quiet_end) == (time(20, 0), time(9, 0))
    assert s.joiner_max_per_day == 3
    assert s.reminder_time == time(10, 0)
    assert s.max_attempts == 5


def test_rejects_unknown_escalation_role(tmp_path, raw):
    bad = {**raw, "escalation": {**raw["escalation"], "two_days_late": ["ceo"]}}
    with pytest.raises(ValidationError, match="unknown escalation recipients"):
        load_rules(_write(tmp_path, bad))


def test_rejects_bad_time(tmp_path, raw):
    bad = {**raw, "messaging": {**raw["messaging"], "reminder_time": "25:00"}}
    with pytest.raises(ValidationError):
        load_rules(_write(tmp_path, bad))


def test_rejects_zero_daily_cap(tmp_path, raw):
    bad = {**raw, "messaging": {**raw["messaging"], "joiner_max_per_day": 0}}
    with pytest.raises(ValidationError):
        load_rules(_write(tmp_path, bad))


def test_rejects_bad_cron(tmp_path, raw):
    bad = {**raw, "schedule": {**raw["schedule"], "sweep": "every 15 minutes"}}
    with pytest.raises(ValidationError, match="cron needs 5 fields"):
        load_rules(_write(tmp_path, bad))


def test_rejects_unknown_key(tmp_path, raw):
    with pytest.raises(ValidationError):
        load_rules(_write(tmp_path, {**raw, "quiet_hours": {"start": "21:00"}}))


def test_tasks_yaml_may_not_keep_its_own_rules(tmp_path, raw):
    tasks = yaml.safe_load(catalog_path().read_text(encoding="utf-8"))
    tasks["rules"] = {"escalation": raw["escalation"]}
    with pytest.raises(ValueError, match="moved to config/rules.yaml"):
        load_catalog(_write(tmp_path, tasks, "tasks.yaml"))
