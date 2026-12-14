"""deploy/config.py reads deploy.env files: comments, quotes, empty values."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("deploy_config", ROOT / "deploy" / "config.py")
assert _spec and _spec.loader
deploy_config = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(deploy_config)


def _parse(tmp_path: Path, text: str) -> dict[str, str]:
    path = tmp_path / "deploy.env"
    path.write_text(text, encoding="utf-8")
    return deploy_config.parse_env(path)


def test_empty_value_with_comment_is_empty(tmp_path: Path) -> None:
    env = _parse(tmp_path, "GCP_PROJECT=                # [REQUIRED]\nB=#x\n")
    assert env == {"GCP_PROJECT": "", "B": ""}


def test_value_comment_and_quotes(tmp_path: Path) -> None:
    env = _parse(
        tmp_path,
        "# heading\n\nA=asia-south1   # region\nB=BigStep HR\nC='a # b'\nD=x#y\n",
    )
    assert env == {"A": "asia-south1", "B": "BigStep HR", "C": "a # b", "D": "x#y"}


def test_bad_line_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        _parse(tmp_path, "not a setting\n")


@pytest.mark.parametrize("name", ["deploy.env.example", "deploy.staging.env.example"])
def test_examples_have_no_comment_values(name: str) -> None:
    env = deploy_config.parse_env(ROOT / name)
    assert not [k for k, v in env.items() if v.startswith("#")]
    for key in (
        "GCP_PROJECT",
        "RUNTIME_SERVICE_ACCOUNT",
        "INVOKER_SERVICE_ACCOUNT",
        "CLOUDSQL_INSTANCE",
    ):
        assert env[key] == "", key
    assert env["ONBOARDING_SEND_ENABLED"] == "false"
