#!/usr/bin/env bash
# Deploy the onboarding agent to Google Cloud: the orchestrator, the agent and the
# dashboard (behind IAP) on Cloud Run, the database migration, the Cloud Tasks queue, the Pub/Sub push subscription and the Scheduler jobs.
#
#   cp deploy.env.example deploy.env      # fill it in (no secrets)
#   ./deploy.sh                           # deploy
#   DRY_RUN=1 ./deploy.sh                 # print every change, make none
#   SKIP_BUILD=1 IMAGE_TAG=<tag> ./deploy.sh   # redeploy images that are already built
#
# Safe to run again: each step creates what is missing and updates what exists.
# Needs: gcloud (signed in, with rights on the project), uv (reads the YAML config).
# Run deploy/setup-iam.sh once first (service accounts and their roles, OA-4).
# Domain-wide delegation is set in the Admin console; setup-iam.sh prints what to enter.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
SKIP_BUILD="${SKIP_BUILD:-0}"
TIME_ZONE="Asia/Kolkata"

# shellcheck source=deploy/lib.sh
source deploy/lib.sh
load_settings
require CLOUDSQL_INSTANCE
[[ "$CLOUDSQL_INSTANCE" == *:*:* ]] || die "CLOUDSQL_INSTANCE must be project:region:instance"

# The dashboard: its own service behind IAP (OA-3). The orchestrator itself cannot sit
# behind IAP: Scheduler, Cloud Tasks and Pub/Sub call it with OIDC tokens whose
# audience is its URL, which IAP does not accept.
IAP_AUDIENCE="/projects/${PROJECT_NUMBER}/locations/${GCP_REGION}/services/${DASHBOARD_SERVICE}"
DASHBOARD_URL="${DASHBOARD_URL:-$DASHBOARD_RUN_URL}"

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
log "1/10 Enabling APIs"
run gcloud services enable "${G[@]}" \
  run.googleapis.com sqladmin.googleapis.com cloudtasks.googleapis.com \
  cloudscheduler.googleapis.com pubsub.googleapis.com workspaceevents.googleapis.com \
  secretmanager.googleapis.com aiplatform.googleapis.com iamcredentials.googleapis.com \
  gmail.googleapis.com calendar-json.googleapis.com chat.googleapis.com \
  drive.googleapis.com sheets.googleapis.com admin.googleapis.com \
  artifactregistry.googleapis.com cloudbuild.googleapis.com iap.googleapis.com

# ---------------------------------------------------------------- 2. secrets
log "2/10 Checking secrets"
exists gcloud secrets describe "$DB_PASSWORD_SECRET" "${G[@]}" ||
  die "secret $DB_PASSWORD_SECRET is missing: create it in Secret Manager first (the Cloud SQL password)"

# ---------------------------------------------------------------- 3. images
log "3/10 Building images"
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
log "4/10 Cloud Tasks queue $TASKS_QUEUE"
if exists gcloud tasks queues describe "$TASKS_QUEUE" --location "$GCP_REGION" "${G[@]}"; then
  echo "queue exists" >&2
else
  run gcloud tasks queues create "$TASKS_QUEUE" --location "$GCP_REGION" "${G[@]}" \
    --max-attempts 10 --min-backoff 10s --max-backoff 600s
fi

# ---------------------------------------------------------------- 5. migrations
log "5/10 Database migrations (job $MIGRATE_JOB)"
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
log "6/10 Agent service $AGENT_SERVICE (private)"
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
log "7/10 Orchestrator service $ORCHESTRATOR_SERVICE"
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
  "AGENT_OIDC_AUDIENCE=$AGENT_URL" \
  "DASHBOARD_URL=$DASHBOARD_URL" \
  "DASHBOARD_AUTH=iap" \
  "IAP_AUDIENCE=$IAP_AUDIENCE"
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

# ---------------------------------------------------------------- 8. dashboard
log "8/10 Dashboard service $DASHBOARD_SERVICE (IAP)"
# The same image and settings as the orchestrator; only signed-in staff reach it.
run gcloud run deploy "$DASHBOARD_SERVICE" "${GR[@]}" \
  --image "$ORCHESTRATOR_IMAGE" \
  --service-account "$RUNTIME_SERVICE_ACCOUNT" \
  --no-allow-unauthenticated --ingress all \
  --set-cloudsql-instances "$CLOUDSQL_INSTANCE" \
  --set-secrets "$ORCH_SECRETS" \
  --env-vars-file "$TMP/orchestrator.yaml" \
  --min-instances 0 --max-instances 2 --memory 512Mi --timeout 60s
run gcloud beta run services update "$DASHBOARD_SERVICE" "${GR[@]}" --iap
# IAP calls the service as its own service agent.
run gcloud run services add-iam-policy-binding "$DASHBOARD_SERVICE" "${GR[@]}" \
  --member "serviceAccount:service-${PROJECT_NUMBER}@gcp-sa-iap.iam.gserviceaccount.com" \
  --role roles/run.invoker
# Who may sign in (the app then checks the people table; HR rights come from roles).
if [[ -n "${DASHBOARD_ACCESS:-}" ]]; then
  IFS=',' read -ra members <<<"$DASHBOARD_ACCESS"
  for m in "${members[@]}"; do
    m="${m// /}"
    [[ -n "$m" ]] || continue
    run gcloud beta iap web add-iam-policy-binding "${G[@]}" --region "$GCP_REGION" \
      --resource-type cloud-run --service "$DASHBOARD_SERVICE" \
      --member "$m" --role roles/iap.httpsResourceAccessor
  done
else
  warn "DASHBOARD_ACCESS is empty: nobody can sign in to the dashboard yet"
fi

# ---------------------------------------------------------------- 9. Pub/Sub
log "9/10 Pub/Sub $PUBSUB_EVENTS_TOPIC -> $ORCHESTRATOR_URL/events"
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

# ---------------------------------------------------------------- 10. Scheduler
log "10/10 Cloud Scheduler jobs (config/rules.yaml schedule, $TIME_ZONE)"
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
Orchestrator: $ORCHESTRATOR_URL (jobs, Cloud Tasks, Pub/Sub, Chat router)
Dashboard:    $DASHBOARD_URL (IAP)
Agent:        $AGENT_URL (private)
Images:       :$IMAGE_TAG
Flags:        ONBOARDING_ENABLED=${ONBOARDING_ENABLED:-false} ONBOARDING_SEND_ENABLED=${ONBOARDING_SEND_ENABLED:-false}
EOF
