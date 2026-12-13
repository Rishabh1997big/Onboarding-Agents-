#!/usr/bin/env bash
# One-time setup of the Cloud SQL database: the Postgres instance, the database, its user
# and the user's password in Secret Manager. Run before deploy/setup-iam.sh (which gives the
# runtime service account access to that secret) and the first ./deploy.sh.
#
#   deploy/setup-db.sh                                  # from the repo root; reads deploy.env
#   DEPLOY_ENV=deploy.staging.env deploy/setup-db.sh    # another environment
#   DRY_RUN=1 deploy/setup-db.sh                        # print every change, make none
#
# Safe to run again: it creates what is missing. The password is made here, stored only in
# Secret Manager (DB_PASSWORD_SECRET) and never printed; if the secret already holds one,
# that password is set on the user again rather than a new one made.
#
# Optional settings in deploy.env (defaults are sized for staging):
#   DB_TIER=db-f1-micro       production: e.g. db-custom-1-3840
#   DB_VERSION=POSTGRES_16
#   DB_EDITION=ENTERPRISE
#   DB_AVAILABILITY=zonal     production: regional
#   DB_DELETION_PROTECTION=true

set -euo pipefail
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# shellcheck source=deploy/lib.sh
source deploy/lib.sh
load_settings
require CLOUDSQL_INSTANCE
[[ "$CLOUDSQL_INSTANCE" == *:*:* ]] || die "CLOUDSQL_INSTANCE must be project:region:instance"
[[ "$DRY_RUN" == 1 ]] && log "DRY RUN: nothing will change"

IFS=':' read -r SQL_PROJECT SQL_REGION SQL_NAME <<<"$CLOUDSQL_INSTANCE"
[[ "$SQL_PROJECT" == "$GCP_PROJECT" ]] ||
  warn "the instance is in $SQL_PROJECT, not $GCP_PROJECT: it must already exist there"
DB_TIER="${DB_TIER:-db-f1-micro}"
DB_VERSION="${DB_VERSION:-POSTGRES_16}"
DB_EDITION="${DB_EDITION:-ENTERPRISE}"
DB_AVAILABILITY="${DB_AVAILABILITY:-zonal}"
DB_DELETION_PROTECTION="${DB_DELETION_PROTECTION:-true}"
S=(--project "$SQL_PROJECT")

log "1/4 APIs"
run gcloud services enable sqladmin.googleapis.com secretmanager.googleapis.com "${G[@]}"

log "2/4 Cloud SQL instance $SQL_NAME ($SQL_REGION)"
if exists gcloud sql instances describe "$SQL_NAME" "${S[@]}"; then
  echo "instance exists" >&2
elif [[ "$SQL_PROJECT" != "$GCP_PROJECT" ]]; then
  die "instance $CLOUDSQL_INSTANCE does not exist (or you cannot see it)"
else
  PROTECT=(--no-deletion-protection)
  [[ "$DB_DELETION_PROTECTION" == true ]] && PROTECT=(--deletion-protection)
  # Creating an instance takes several minutes.
  run gcloud sql instances create "$SQL_NAME" "${S[@]}" \
    --region "$SQL_REGION" --database-version "$DB_VERSION" --edition "$DB_EDITION" \
    --tier "$DB_TIER" --availability-type "$DB_AVAILABILITY" \
    --storage-type SSD --storage-size 10 --storage-auto-increase \
    --backup-start-time 21:00 --enable-point-in-time-recovery \
    "${PROTECT[@]}"
fi

log "3/4 Database $DB_NAME"
if exists gcloud sql databases describe "$DB_NAME" --instance "$SQL_NAME" "${S[@]}"; then
  echo "database exists" >&2
else
  run gcloud sql databases create "$DB_NAME" --instance "$SQL_NAME" "${S[@]}"
fi

log "4/4 User $DB_USER, password in secret $DB_PASSWORD_SECRET"
if [[ "$DRY_RUN" == 1 ]]; then
  echo "+ (make or read the password; store it in $DB_PASSWORD_SECRET; set it on $DB_USER)" >&2
else
  PASSWORD=""
  if exists gcloud secrets versions describe latest --secret "$DB_PASSWORD_SECRET" "${G[@]}"; then
    echo "secret has a password: setting it on $DB_USER again" >&2
    PASSWORD="$(gcloud secrets versions access latest --secret "$DB_PASSWORD_SECRET" "${G[@]}")"
  else
    PASSWORD="$(head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32)"
    [[ ${#PASSWORD} -eq 32 ]] || die "could not make a password"
    if ! exists gcloud secrets describe "$DB_PASSWORD_SECRET" "${G[@]}"; then
      echo "+ gcloud secrets create $DB_PASSWORD_SECRET --replication-policy automatic" >&2
      gcloud secrets create "$DB_PASSWORD_SECRET" "${G[@]}" --replication-policy automatic >/dev/null
    fi
    echo "+ gcloud secrets versions add $DB_PASSWORD_SECRET --data-file - (password hidden)" >&2
    printf '%s' "$PASSWORD" |
      gcloud secrets versions add "$DB_PASSWORD_SECRET" "${G[@]}" --data-file - >/dev/null
  fi
  if exists gcloud sql users describe "$DB_USER" --instance "$SQL_NAME" "${S[@]}"; then
    echo "+ gcloud sql users set-password $DB_USER (password hidden)" >&2
    gcloud sql users set-password "$DB_USER" --instance "$SQL_NAME" "${S[@]}" \
      --password "$PASSWORD" >/dev/null
  else
    echo "+ gcloud sql users create $DB_USER (password hidden)" >&2
    gcloud sql users create "$DB_USER" --instance "$SQL_NAME" "${S[@]}" \
      --password "$PASSWORD" >/dev/null
  fi
  unset PASSWORD
fi

log "Done"
echo "Next: deploy/setup-iam.sh (gives the runtime service account the secret), then ./deploy.sh" >&2
