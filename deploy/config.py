"""Helper for deploy.sh: read deploy.env and config/rules.yaml, write Cloud Run env files.

Run through the orchestrator's environment (it has PyYAML):
  uv run --project orchestrator --no-dev python deploy/config.py <command> ...

Commands
  vars <deploy.env>                    shell `export` lines for every setting (quoted)
  schedule <rules.yaml>                one line per Scheduler job: name, route, cron (tab-separated)
  scopes                               the domain-wide delegation scopes, comma-separated
  env-file <deploy.env> <out> <service> [KEY=VALUE ...]
                                       the service's runtime settings as a YAML env-vars file
                                       for `gcloud run deploy --env-vars-file`; KEY=VALUE adds
                                       values deploy.sh works out (URLs, project ...)

deploy.env is KEY=VALUE per line. Values may hold spaces and commas; a ` #` starts a
comment unless the value is quoted. No secrets: they come from Secret Manager.
"""

from __future__ import annotations

import json
import re
import shlex
import sys
from pathlib import Path

import yaml

_LINE = re.compile(r"^([A-Z][A-Z0-9_]*)=(.*)$")

# Runtime settings passed through from deploy.env, per service (names or PREFIX_*).
RUNTIME = {
    "orchestrator": (
        "APP_ENV",
        "LOG_LEVEL",
        "ONBOARDING_ENABLED",
        "ONBOARDING_SEND_ENABLED",
        "ONBOARDING_PILOT_ALLOWLIST",
        "USE_STUB_CLIENTS",
        "WORKSPACE_SERVICE_ACCOUNT_EMAIL",
        "WORKSPACE_IMPERSONATE_USER",
        "WORKSPACE_ADMIN_USER",
        "MAIL_FROM_NAME",
        "CHAT_APP_SA",
        "CHAT_APP_ID",
        "CHAT_ROUTER_URL",
        "CHAT_ROUTER_SERVICE_ACCOUNT",
        "DASHBOARD_ADMINS",
        "HRMS_BASE_URL",
        "HRMS_KEY_HEADER",
        "EMAIL_*",
        "CHAT_SPACE_*",
        "SHEET_*",
        "DRIVE_*",
    ),
    "agent": ("LOG_LEVEL", "GEMINI_MODEL"),
    "migrate": (),
}

# Never set on Cloud Run, whatever deploy.env says.
FORBIDDEN = {"ALLOW_UNAUTHENTICATED_DEV", "DEV_USER_EMAIL", "DATABASE_URL", "DB_PASSWORD"}

REPORTS = ("daily", "readiness", "weekly", "monthly")


def parse_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _LINE.match(line)
        if not m:
            raise SystemExit(f"{path}:{n}: expected KEY=VALUE, got {raw!r}")
        key, value = m.group(1), m.group(2).strip()
        if value[:1] in ("'", '"'):
            q = value[0]
            end = value.find(q, 1)
            if end < 0:
                raise SystemExit(f"{path}:{n}: unclosed quote")
            value = value[1:end]
        else:
            # `KEY=   # comment` is an empty value, not the comment.
            value = re.split(r"(?:^|\s+)#", value, maxsplit=1)[0].strip()
        out[key] = value
    return out


def _wanted(key: str, patterns: tuple[str, ...]) -> bool:
    return any(key.startswith(p[:-1]) if p.endswith("*") else key == p for p in patterns)


def cmd_vars(path: str) -> None:
    for key, value in parse_env(Path(path)).items():
        print(f"export {key}={shlex.quote(value)}")


def cmd_schedule(path: str) -> None:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    sched = data["schedule"]
    print(f"onboarding-sweep\t/jobs/sweep\t{sched['sweep']}")
    print(f"onboarding-sync-joiners\t/jobs/sync-joiners\t{sched['sync_joiners']}")
    for kind in REPORTS:
        print(f"onboarding-report-{kind}\t/jobs/reports/{kind}\t{sched['reports'][kind]}")


def cmd_env_file(path: str, out: str, service: str, extra: list[str]) -> None:
    if service not in RUNTIME:
        raise SystemExit(f"unknown service {service!r}; known: {sorted(RUNTIME)}")
    settings = parse_env(Path(path))
    env = {k: v for k, v in settings.items() if v and _wanted(k, RUNTIME[service])}
    for item in extra:
        key, sep, value = item.partition("=")
        if not sep:
            raise SystemExit(f"expected KEY=VALUE, got {item!r}")
        env[key] = value
    bad = sorted(FORBIDDEN & env.keys())
    if bad:
        raise SystemExit(f"refusing to set {', '.join(bad)} on Cloud Run")
    # JSON is valid YAML, and quotes every value as a string.
    Path(out).write_text(
        "\n".join(f"{json.dumps(k)}: {json.dumps(v)}" for k, v in sorted(env.items())) + "\n",
        encoding="utf-8",
    )


def cmd_scopes() -> None:
    from onboarding_orchestrator.clients.google_auth import DELEGATED_SCOPES

    print(",".join(DELEGATED_SCOPES))


def main(argv: list[str]) -> None:
    if argv[:1] == ["scopes"]:
        cmd_scopes()
    elif len(argv) >= 2 and argv[0] == "vars":
        cmd_vars(argv[1])
    elif len(argv) >= 2 and argv[0] == "schedule":
        cmd_schedule(argv[1])
    elif len(argv) >= 4 and argv[0] == "env-file":
        cmd_env_file(argv[1], argv[2], argv[3], argv[4:])
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
