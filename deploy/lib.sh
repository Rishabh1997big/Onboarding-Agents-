# Shared by deploy.sh and deploy/setup-iam.sh: settings, dry run, logging.
# Source it from the repo root after setting DEPLOY_ENV (default deploy.env).

DEPLOY_ENV="${DEPLOY_ENV:-deploy.env}"
DRY_RUN="${DRY_RUN:-0}"

log() { printf '\n==> %s\n' "$*" >&2; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
die() { printf '%s: %s\n' "$(basename "$0")" "$*" >&2; exit 1; }

# Changes go through run: printed always, skipped in a dry run. Reads call gcloud directly.
run() {
  printf '+ %s\n' "$*" >&2
  if [[ "$DRY_RUN" != 1 ]]; then "$@"; fi
}

helper() { uv run --quiet --project orchestrator --no-dev python deploy/config.py "$@"; }

exists() { "$@" >/dev/null 2>&1; }

require() {
  local missing=()
  for name in "$@"; do [[ -n "${!name:-}" ]] || missing+=("$name"); done
  ((${#missing[@]} == 0)) || die "set these in $DEPLOY_ENV: ${missing[*]}"
}

load_settings() {
  command -v gcloud >/dev/null || die "gcloud is not installed"
  command -v uv >/dev/null || die "uv is not installed"
  [[ -f "$DEPLOY_ENV" ]] || die "$DEPLOY_ENV not found: cp deploy.env.example deploy.env and fill it in"
  eval "$(helper vars "$DEPLOY_ENV")"
  require GCP_PROJECT GCP_REGION RUNTIME_SERVICE_ACCOUNT INVOKER_SERVICE_ACCOUNT

  ORCHESTRATOR_SERVICE="${ORCHESTRATOR_SERVICE:-onboarding-orchestrator}"
  DASHBOARD_SERVICE="${DASHBOARD_SERVICE:-onboarding-dashboard}"
  AGENT_SERVICE="${AGENT_SERVICE:-onboarding-agent}"
  AGENT_SERVICE_ACCOUNT="${AGENT_SERVICE_ACCOUNT:-$RUNTIME_SERVICE_ACCOUNT}"
  MIGRATE_JOB="${MIGRATE_JOB:-onboarding-migrate}"
  ARTIFACT_REPO="${ARTIFACT_REPO:-onboarding}"
  DB_NAME="${DB_NAME:-onboarding}"
  DB_USER="${DB_USER:-onboarding}"
  DB_PASSWORD_SECRET="${DB_PASSWORD_SECRET:-onboarding-db-password}"
  TASKS_QUEUE="${TASKS_QUEUE:-onboarding}"
  PUBSUB_EVENTS_TOPIC="${PUBSUB_EVENTS_TOPIC:-onboarding-chat-events}"
  PUBSUB_EVENTS_SUBSCRIPTION="${PUBSUB_EVENTS_SUBSCRIPTION:-onboarding-chat-events-push}"
  VERTEX_LOCATION="${VERTEX_LOCATION:-$GCP_REGION}"

  G=(--project "$GCP_PROJECT")
  GR=(--project "$GCP_PROJECT" --region "$GCP_REGION")

  PROJECT_NUMBER="$(gcloud projects describe "$GCP_PROJECT" --format='value(projectNumber)')"
  [[ -n "$PROJECT_NUMBER" ]] || die "cannot read project $GCP_PROJECT (signed in? right project?)"

  # Cloud Run URLs are known before the first deploy: https://<service>-<number>.<region>.run.app
  ORCHESTRATOR_URL="https://${ORCHESTRATOR_SERVICE}-${PROJECT_NUMBER}.${GCP_REGION}.run.app"
  DASHBOARD_RUN_URL="https://${DASHBOARD_SERVICE}-${PROJECT_NUMBER}.${GCP_REGION}.run.app"
  AGENT_URL="https://${AGENT_SERVICE}-${PROJECT_NUMBER}.${GCP_REGION}.run.app"
}
