#!/usr/bin/env bash
# One-time setup of the service accounts and their roles (OA-4). Run before the first
# ./deploy.sh, by someone who can change IAM on the project.
#
#   deploy/setup-iam.sh              # from the repo root; reads deploy.env
#   DRY_RUN=1 deploy/setup-iam.sh    # print every change, make none
#
# Safe to run again (bindings are added, never removed). What it cannot do, domain-wide
# delegation in the Admin console, it prints at the end with the exact values to enter.
#
#   RUNTIME_SERVICE_ACCOUNT   orchestrator and dashboard
#     project: cloudsql.client, cloudtasks.enqueuer
#     secrets: secretAccessor on DB_PASSWORD_SECRET (and HRMS_KEY_SECRET)
#     on INVOKER_SERVICE_ACCOUNT: serviceAccountUser (Cloud Tasks put its OIDC token on tasks)
#     on WORKSPACE_SERVICE_ACCOUNT_EMAIL: serviceAccountTokenCreator (signs the delegation JWT)
#     on CHAT_APP_SA: serviceAccountTokenCreator (posts as the HR Assistant app)
#   AGENT_SERVICE_ACCOUNT     project: aiplatform.user (Gemini on Vertex)
#   INVOKER_SERVICE_ACCOUNT   run.invoker on the orchestrator (deploy.sh adds it per service)
#   Pub/Sub service agent     serviceAccountTokenCreator on the invoker (push with OIDC)

set -euo pipefail
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# shellcheck source=deploy/lib.sh
source deploy/lib.sh
load_settings
[[ "$DRY_RUN" == 1 ]] && log "DRY RUN: nothing will change"

project_sa() { [[ "$1" == *"@${GCP_PROJECT}.iam.gserviceaccount.com" ]]; }

ensure_sa() {
  local email="$1" title="$2"
  if exists gcloud iam service-accounts describe "$email" "${G[@]}"; then
    echo "$email exists" >&2
  elif project_sa "$email"; then
    run gcloud iam service-accounts create "${email%%@*}" "${G[@]}" --display-name "$title"
  else
    die "$email is in another project and does not exist (or you cannot see it)"
  fi
}

project_role() {
  run gcloud projects add-iam-policy-binding "$GCP_PROJECT" \
    --member "serviceAccount:$1" --role "$2" --condition None --quiet >/dev/null
}

# A role on another service account; that account may live in another project (the shared
# Workspace / Chat app accounts), where we may not have rights: then say who must do it.
sa_role() {
  local target="$1" member="$2" role="$3"
  printf '+ gcloud iam service-accounts add-iam-policy-binding %s --member %s --role %s\n' \
    "$target" "$member" "$role" >&2
  [[ "$DRY_RUN" == 1 ]] && return 0
  if ! gcloud iam service-accounts add-iam-policy-binding "$target" \
      --project "$(sa_project "$target")" --member "$member" --role "$role" --quiet >/dev/null; then
    warn "could not grant $role on $target to $member: ask the owner of $(sa_project "$target")"
    MANUAL+=("$role on $target for $member")
  fi
}

sa_project() { local d="${1#*@}"; echo "${d%%.iam.gserviceaccount.com}"; }

MANUAL=()

log "1/5 Service accounts"
ensure_sa "$RUNTIME_SERVICE_ACCOUNT" "Onboarding orchestrator"
ensure_sa "$INVOKER_SERVICE_ACCOUNT" "Onboarding invoker (Scheduler, Tasks, Pub/Sub)"
[[ "$AGENT_SERVICE_ACCOUNT" == "$RUNTIME_SERVICE_ACCOUNT" ]] ||
  ensure_sa "$AGENT_SERVICE_ACCOUNT" "Onboarding agent (Gemini)"

log "2/5 Project roles"
project_role "$RUNTIME_SERVICE_ACCOUNT" roles/cloudsql.client
project_role "$RUNTIME_SERVICE_ACCOUNT" roles/cloudtasks.enqueuer
project_role "$AGENT_SERVICE_ACCOUNT" roles/aiplatform.user

log "3/5 Secrets"
for secret in "$DB_PASSWORD_SECRET" ${HRMS_KEY_SECRET:-}; do
  if exists gcloud secrets describe "$secret" "${G[@]}"; then
    run gcloud secrets add-iam-policy-binding "$secret" "${G[@]}" \
      --member "serviceAccount:$RUNTIME_SERVICE_ACCOUNT" --role roles/secretmanager.secretAccessor \
      --quiet >/dev/null
  else
    warn "secret $secret does not exist yet: create it, then run this again"
  fi
done

log "4/5 Acting as other service accounts"
sa_role "$INVOKER_SERVICE_ACCOUNT" "serviceAccount:$RUNTIME_SERVICE_ACCOUNT" roles/iam.serviceAccountUser
sa_role "$INVOKER_SERVICE_ACCOUNT" \
  "serviceAccount:service-${PROJECT_NUMBER}@gcp-sa-pubsub.iam.gserviceaccount.com" \
  roles/iam.serviceAccountTokenCreator
if [[ -n "${WORKSPACE_SERVICE_ACCOUNT_EMAIL:-}" ]]; then
  sa_role "$WORKSPACE_SERVICE_ACCOUNT_EMAIL" "serviceAccount:$RUNTIME_SERVICE_ACCOUNT" \
    roles/iam.serviceAccountTokenCreator
else
  warn "WORKSPACE_SERVICE_ACCOUNT_EMAIL is empty: Gmail, Calendar, Sheets ... will not work"
fi
if [[ -n "${CHAT_APP_SA:-}" ]]; then
  sa_role "$CHAT_APP_SA" "serviceAccount:$RUNTIME_SERVICE_ACCOUNT" roles/iam.serviceAccountTokenCreator
else
  warn "CHAT_APP_SA is empty: Chat messages and cards will not work"
fi

log "5/5 Domain-wide delegation (Admin console, by a Workspace super admin)"
if [[ -n "${WORKSPACE_SERVICE_ACCOUNT_EMAIL:-}" ]]; then
  CLIENT_ID="$(gcloud iam service-accounts describe "$WORKSPACE_SERVICE_ACCOUNT_EMAIL" \
    --project "$(sa_project "$WORKSPACE_SERVICE_ACCOUNT_EMAIL")" \
    --format='value(oauth2ClientId)' 2>/dev/null || true)"
  cat >&2 <<EOF
admin.google.com > Security > Access and data control > API controls >
Manage domain-wide delegation > Add new (or edit the existing entry):

  Client ID:    ${CLIENT_ID:-<oauth2ClientId of $WORKSPACE_SERVICE_ACCOUNT_EMAIL>}
  OAuth scopes: $(helper scopes)

If the shared service account already has an entry (the HR agent's), add the missing
scopes to it instead of a second entry. The Sheets scope is still to be confirmed (OA-13).
EOF
fi

log "Done"
if ((${#MANUAL[@]})); then
  warn "still to grant by the owners of the other projects:"
  printf '  - %s\n' "${MANUAL[@]}" >&2
fi
