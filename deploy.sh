#!/usr/bin/env bash
# Deploy the onboarding agent to Google Cloud: both Cloud Run services, the database
# migration, the Cloud Tasks queue, the Pub/Sub push subscription and the Scheduler jobs.
#
#   cp deploy.env.example deploy.env      # fill it in (no secrets)
#   ./deploy.sh                           # deploy
#   DRY_RUN=1 ./deploy.sh                 # print every change, make none
#   SKIP_BUILD=1 IMAGE_TAG=<tag> ./deploy.sh   # redeploy images that are already built
#
# Safe to run again: each step creates what is missing and updates what exists.
# Needs: gcloud (signed in, with rights on the project), uv (reads the YAML config).
# Not done here (see the tickets): project-level IAM roles and domain-wide delegation
# (OA-4), IAP in front of the dashboard (OA-3).

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
DEPLOY_ENV="${DEPLOY_ENV:-deploy.env}"
DRY_RUN="${DRY_RUN:-0}"
SKIP_BUILD="${SKIP_BUILD:-0}"

log() { printf '\n==> %s\n' "$*" >&2; }
die() { printf 'deploy.sh: %s\n' "$*" >&2; exit 1; }

# Changes go through run: printed always, skipped in a dry run. Reads call gcloud directly.
run() {
  printf '+ %s\n' "$*" >&2
  if [[ "$DRY_RUN" != 1 ]]; then "$@"; fi
}

helper() { uv run --quiet --project orchestrator --no-dev python deploy/config.py "$@"; }

exists() { "$@" >/dev/null 2>&1; }

# ---------------------------------------------------------------- settings
command -v gcloud >/dev/null || die "gcloud is not installed"
command -v uv >/dev/null || die "uv is not installed"
[[ -f "$DEPLOY_ENV" ]] || die "$DEPLOY_ENV not found: cp deploy.env.example deploy.env and fill it in"

eval "$(helper vars "$DEPLOY_ENV")"

require() {
  local missing=()
  for name in "$@"; do [[ -n "${!name:-}" ]] || missing+=("$name"); done
  ((${#missing[@]} == 0)) || die "set these in $DEPLOY_ENV: ${missing[*]}"
}
require GCP_PROJECT GCP_REGION RUNTIME_SERVICE_ACCOUNT INVOKER_SERVICE_ACCOUNT CLOUDSQL_INSTANCE

ORCHESTRATOR_SERVICE="${ORCHESTRATOR_SERVICE:-onboarding-orchestrator}"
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
TIME_ZONE="Asia/Kolkata"

[[ "$CLOUDSQL_INSTANCE" == *:*:* ]] || die "CLOUDSQL_INSTANCE must be project:region:instance"

G=(--project "$GCP_PROJECT")
GR=(--project "$GCP_PROJECT" --region "$GCP_REGION")

PROJECT_NUMBER="$(gcloud projects describe "$GCP_PROJECT" --format='value(projectNumber)')"
[[ -n "$PROJECT_NUMBER" ]] || die "cannot read project $GCP_PROJECT (signed in? right project?)"

# Cloud Run URLs are known before the first deploy: https://<service>-<number>.<region>.run.app
ORCHESTRATOR_URL="https://${ORCHESTRATOR_SERVICE}-${PROJECT_NUMBER}.${GCP_REGION}.run.app"
AGENT_URL="https://${AGENT_SERVICE}-${PROJECT_NUMBER}.${GCP_REGION}.run.app"

if [[ -z "${IMAGE_TAG:-}" ]]; then
  IMAGE_TAG="$(git rev-parse --short HEAD)"
  [[ -z "$(git status --porcelain)" ]] || IMAGE_TAG="${IMAGE_TAG}-dirty-$(date +%Y%m%d%H%M%S)"
fi
REGISTRY="${GCP_REGION}-docker.pkg.dev/${GCP_PROJECT}/${ARTIFACT_REPO}"
ORCHESTRATOR_IMAGE="${REGISTRY}/orchestrator:${IMAGE_TAG}"
AGENT_IMAGE="${REGISTRY}/agent:${IMAGE_TAG}"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

log "Project $GCP_PROJECT ($PROJECT_NUMBER), region $GCP_REGION, images :$IMAGE_TAG"
[[ "$DRY_RUN" == 1 ]] && log "DRY RUN: nothing will change"

# ---------------------------------------------------------------- 1. APIs
log "1/9 Enabling APIs"
run gcloud services enable "${G[@]}" \
  run.googleapis.com sqladmin.googleapis.com cloudtasks.googleapis.com \
  cloudscheduler.googleapis.com pubsub.googleapis.com workspaceevents.googleapis.com \
  secretmanager.googleapis.com aiplatform.googleapis.com iamcredentials.googleapis.com \
  gmail.googleapis.com calendar-json.googleapis.com chat.googleapis.com \
  drive.googleapis.com sheets.googleapis.com admin.googleapis.com \
  artifactregistry.googleapis.com cloudbuild.googleapis.com

# ---------------------------------------------------------------- 2. secrets
log "2/9 Checking secrets"
exists gcloud secrets describe "$DB_PASSWORD_SECRET" "${G[@]}" ||
  die "secret $DB_PASSWORD_SECRET is missing: create it in Secret Manager first (the Cloud SQL password)"

# ---------------------------------------------------------------- 3. images
log "3/9 Building images"
if exists gcloud artifacts repositories describe "$ARTIFACT_REPO" --location "$GCP_REGION" "${G[@]}"; then
  echo "Artifact Registry $ARTIFACT_REPO exists" >&2
else
  run gcloud artifacts repositories create "$ARTIFACT_REPO" --location "$GCP_REGION" \
    --repository-format docker "${G[@]}"
fi
if [[ "$SKIP_BUILD" == 1 ]]; then
  echo "SKIP_BUILD=1: using $IMAGE_TAG as built" >&2
else
  run gcloud builds submit . "${G[@]}" --region "$GCP_REGION" --config deploy/cloudbuild.yaml \
    --substitutions "_ORCHESTRATOR_IMAGE=${ORCHESTRATOR_IMAGE},_AGENT_IMAGE=${AGENT_IMAGE}"
fi

# ---------------------------------------------------------------- 4. Cloud Tasks
log "4/9 Cloud Tasks queue $TASKS_QUEUE"
if exists gcloud tasks queues describe "$TASKS_QUEUE" --location "$GCP_REGION" "${G[@]}"; then
  echo "queue exists" >&2
else
  run gcloud tasks queues create "$TASKS_QUEUE" --location "$GCP_REGION" "${G[@]}" \
    --max-attempts 10 --min-backoff 10s --max-backoff 600s
fi

# ---------------------------------------------------------------- 5. migrations
log "5/9 Database migrations (job $MIGRATE_JOB)"
DB_ENV=("CLOUDSQL_INSTANCE_CONNECTION_NAME=$CLOUDSQL_INSTANCE" "DB_NAME=$DB_NAME" "DB_USER=$DB_USER")
helper env-file "$DEPLOY_ENV" "$TMP/migrate.yaml" migrate "${DB_ENV[@]}"
run gcloud run jobs deploy "$MIGRATE_JOB" "${GR[@]}" \
  --image "$ORCHESTRATOR_IMAGE" \
  --command alembic --args upgrade,head \
  --service-account "$RUNTIME_SERVICE_ACCOUNT" \
  --set-cloudsql-instances "$CLOUDSQL_INSTANCE" \
  --set-secrets "DB_PASSWORD=${DB_PASSWORD_SECRET}:latest" \
  --env-vars-file "$TMP/migrate.yaml" \
  --max-retries 0 --task-timeout 600s
run gcloud run jobs execute "$MIGRATE_JOB" "${GR[@]}" --wait

# ---------------------------------------------------------------- 6. agent
log "6/9 Agent service $AGENT_SERVICE (private)"
helper env-file "$DEPLOY_ENV" "$TMP/agent.yaml" agent \
  "GOOGLE_GENAI_USE_VERTEXAI=true" \
  "GOOGLE_CLOUD_PROJECT=$GCP_PROJECT" \
  "GOOGLE_CLOUD_LOCATION=$VERTEX_LOCATION" \
  "AGENT_OIDC_AUDIENCE=$AGENT_URL" \
  "ORCHESTRATOR_SERVICE_ACCOUNT=$RUNTIME_SERVICE_ACCOUNT"
run gcloud run deploy "$AGENT_SERVICE" "${GR[@]}" \
  --image "$AGENT_IMAGE" \
  --service-account "$AGENT_SERVICE_ACCOUNT" \
  --no-allow-unauthenticated --ingress all \
  --env-vars-file "$TMP/agent.yaml" \
  --min-instances 0 --max-instances 3 --memory 1Gi --timeout 120s
run gcloud run services add-iam-policy-binding "$AGENT_SERVICE" "${GR[@]}" \
  --member "serviceAccount:$RUNTIME_SERVICE_ACCOUNT" --role roles/run.invoker

# ---------------------------------------------------------------- 7. orchestrator
log "7/9 Orchestrator service $ORCHESTRATOR_SERVICE"
ORCH_SECRETS="DB_PASSWORD=${DB_PASSWORD_SECRET}:latest"
if [[ -n "${HRMS_KEY_SECRET:-}" ]]; then
  ORCH_SECRETS+=",HRMS_ONBOARDING_KEY=${HRMS_KEY_SECRET}:latest"
fi
helper env-file "$DEPLOY_ENV" "$TMP/orchestrator.yaml" orchestrator "${DB_ENV[@]}" \
  "GOOGLE_CLOUD_PROJECT=$GCP_PROJECT" \
  "CLOUD_TASKS_LOCATION=$GCP_REGION" \
  "CLOUD_TASKS_QUEUE=$TASKS_QUEUE" \
  "ORCHESTRATOR_URL=$ORCHESTRATOR_URL" \
  "ORCHESTRATOR_OIDC_AUDIENCE=$ORCHESTRATOR_URL" \
  "INVOKER_SERVICE_ACCOUNT=$INVOKER_SERVICE_ACCOUNT" \
  "AGENT_URL=$AGENT_URL" \
  "AGENT_OIDC_AUDIENCE=$AGENT_URL"
run gcloud run deploy "$ORCHESTRATOR_SERVICE" "${GR[@]}" \
  --image "$ORCHESTRATOR_IMAGE" \
  --service-account "$RUNTIME_SERVICE_ACCOUNT" \
  --no-allow-unauthenticated --ingress all \
  --set-cloudsql-instances "$CLOUDSQL_INSTANCE" \
  --set-secrets "$ORCH_SECRETS" \
  --env-vars-file "$TMP/orchestrator.yaml" \
  --min-instances 0 --max-instances 5 --memory 512Mi --timeout 300s
# Scheduler, Cloud Tasks and Pub/Sub call it with the invoker's OIDC token.
run gcloud run services add-iam-policy-binding "$ORCHESTRATOR_SERVICE" "${GR[@]}" \
  --member "serviceAccount:$INVOKER_SERVICE_ACCOUNT" --role roles/run.invoker

# ---------------------------------------------------------------- 8. Pub/Sub
log "8/9 Pub/Sub $PUBSUB_EVENTS_TOPIC -> $ORCHESTRATOR_URL/events"
if exists gcloud pubsub topics describe "$PUBSUB_EVENTS_TOPIC" "${G[@]}"; then
  echo "topic exists" >&2
else
  run gcloud pubsub topics create "$PUBSUB_EVENTS_TOPIC" "${G[@]}"
fi
PUSH=(--push-endpoint "$ORCHESTRATOR_URL/events"
      --push-auth-service-account "$INVOKER_SERVICE_ACCOUNT"
      --push-auth-token-audience "$ORCHESTRATOR_URL")
if exists gcloud pubsub subscriptions describe "$PUBSUB_EVENTS_SUBSCRIPTION" "${G[@]}"; then
  run gcloud pubsub subscriptions modify-push-config "$PUBSUB_EVENTS_SUBSCRIPTION" "${G[@]}" "${PUSH[@]}"
else
  run gcloud pubsub subscriptions create "$PUBSUB_EVENTS_SUBSCRIPTION" "${G[@]}" \
    --topic "$PUBSUB_EVENTS_TOPIC" --ack-deadline 60 "${PUSH[@]}"
fi

# ---------------------------------------------------------------- 9. Scheduler
log "9/9 Cloud Scheduler jobs (config/rules.yaml schedule, $TIME_ZONE)"
while IFS=$'\t' read -r job route cron; do
  [[ -n "$job" ]] || continue
  if exists gcloud scheduler jobs describe "$job" --location "$GCP_REGION" "${G[@]}"; then
    verb=update
  else
    verb=create
  fi
  run gcloud scheduler jobs "$verb" http "$job" --location "$GCP_REGION" "${G[@]}" \
    --schedule "$cron" --time-zone "$TIME_ZONE" \
    --uri "${ORCHESTRATOR_URL}${route}" --http-method POST \
    --oidc-service-account-email "$INVOKER_SERVICE_ACCOUNT" \
    --oidc-token-audience "$ORCHESTRATOR_URL" \
    --attempt-deadline 300s
done < <(helper schedule config/rules.yaml)

log "Done"
cat >&2 <<EOF
Orchestrator: $ORCHESTRATOR_URL
Agent:        $AGENT_URL (private)
Images:       :$IMAGE_TAG
Flags:        ONBOARDING_ENABLED=${ONBOARDING_ENABLED:-false} ONBOARDING_SEND_ENABLED=${ONBOARDING_SEND_ENABLED:-false}
EOF
