# Staging deploy

Staging runs the whole system on Google Cloud in **shadow mode**
(`ONBOARDING_SEND_ENABLED=false`): every job, draft and approval runs and is logged, but
nothing is sent to anyone. Settings live in `deploy.staging.env` (git-ignored); every script
reads it through `DEPLOY_ENV`. No secret is ever written to a file: the database password is
made by `deploy/setup-db.sh` straight into Secret Manager.

Every blank setting, and who to ask for it: [STAGING-VALUES.md](STAGING-VALUES.md).

## 0. What you need first

| Need | From whom | Used in |
|---|---|---|
| A GCP project for staging, with billing on | GCP admin | everything |
| On that project: Owner, or Editor + Project IAM Admin + Secret Manager Admin | GCP admin | steps 2 to 4 |
| `gcloud` and `uv` on your machine (Git Bash on Windows) | you | every step |
| The Workspace delegation service account, the HR Assistant app's SA, the router's SA and URL | existing-agents team (questions Message 1) | `WORKSPACE_*`, `CHAT_*` lines; staging comes up without them, and Gmail, Calendar and Chat stay off until they are set |
| A Workspace super admin, for domain-wide delegation | IT | after step 3 |

Install the Google Cloud CLI (Windows), then sign in in a new terminal:

```powershell
winget install --id Google.CloudSDK -e
```

```powershell
gcloud auth login
```

## 1. Fill in the settings

```bash
cp deploy.staging.env.example deploy.staging.env
```

Set at least `GCP_PROJECT`, `RUNTIME_SERVICE_ACCOUNT`, `INVOKER_SERVICE_ACCOUNT`,
`CLOUDSQL_INSTANCE` and `DASHBOARD_ACCESS`. The example shows the names to use.

## 2. Database (once): `deploy/setup-db.sh`

Creates the Cloud SQL Postgres instance (smallest tier, about 5 to 10 minutes), the database,
the user and its password in the `onboarding-db-password` secret.

```bash
DEPLOY_ENV=deploy.staging.env DRY_RUN=1 deploy/setup-db.sh   # look first
DEPLOY_ENV=deploy.staging.env deploy/setup-db.sh
```

## 3. Service accounts and roles (once): `deploy/setup-iam.sh`

Creates the runtime, invoker (and agent) service accounts, grants their roles, gives the
runtime account the DB password secret, and prints the domain-wide delegation entry for the
Admin console (client id and scopes) for IT to add.

```bash
DEPLOY_ENV=deploy.staging.env DRY_RUN=1 deploy/setup-iam.sh
DEPLOY_ENV=deploy.staging.env deploy/setup-iam.sh
```

Roles on service accounts of other projects (the shared Workspace and Chat app accounts) it
cannot grant itself: it lists them at the end, for the owners of those projects.

## 4. Deploy: `./deploy.sh`

Enables the APIs, builds both images with Cloud Build, creates the Cloud Tasks queue, runs the
migrations, deploys the agent, orchestrator and dashboard (behind IAP), the Pub/Sub push
subscription and the six Scheduler jobs. Run it again after every change; it is safe to repeat.

```bash
DEPLOY_ENV=deploy.staging.env DRY_RUN=1 ./deploy.sh
DEPLOY_ENV=deploy.staging.env ./deploy.sh
```

Commit first: images are tagged with the commit, and a dirty tree gets a `-dirty-<time>` tag.

## 5. Check it works

1. **Health:** `/healthz` on the orchestrator (it accepts only callers with `run.invoker`):
   `curl -H "Authorization: Bearer $(gcloud auth print-identity-token)" <orchestrator URL>/healthz`
2. **Dashboard:** open the dashboard URL that `deploy.sh` printed, sign in with an account in
   `DASHBOARD_ACCESS`; an email in `DASHBOARD_ADMINS` can add a test joiner.
3. **Jobs:** Cloud Scheduler > `onboarding-sweep` > Force run, then the orchestrator's logs
   (Cloud Run > Logs) show the sweep; the outbox shows messages as held in shadow mode.
4. **Agent:** a draft for the test joiner shows Gemini's text on the approval card in the dashboard.

## Undo and redeploy

- Back to the previous revision: Cloud Run > service > Revisions > send 100% traffic to it, or
  `gcloud run services update-traffic <service> --to-revisions <revision>=100 --region asia-south1`.
- Redeploy images that are already built: `SKIP_BUILD=1 IMAGE_TAG=<tag> DEPLOY_ENV=deploy.staging.env ./deploy.sh`.
- Stop all jobs at once: set `ONBOARDING_ENABLED=false` and run `./deploy.sh` again.

## Before turning sends on (not on staging by default)

Set `ONBOARDING_SEND_ENABLED=true` only with `ONBOARDING_PILOT_ALLOWLIST` holding test
addresses, and every `EMAIL_*`, `CHAT_SPACE_*`, `SHEET_*` and `DRIVE_*` setting pointing at
test addresses, spaces and copies, never the real ones.
