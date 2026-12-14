# Staging values: what to fill in and who has it

Every blank in `deploy.staging.env.example`, and who to ask for it. Copy that file to
`deploy.staging.env` (git-ignored) and fill it in as answers arrive. The steps are in
[STAGING.md](STAGING.md).

**Rules**
- No passwords, keys or tokens go in this file or in `deploy.staging.env`. Secrets live only
  in Secret Manager; the env file holds a secret's *name* (e.g. `HRMS_KEY_SECRET`).
- Staging uses **test** addresses, **test** Chat spaces and **copies** of the sheets, never the
  real ones. Sending stays off (`ONBOARDING_SEND_ENABLED=false`).
- Ask only for what's still blank. Ticked rows already have a value or a default.

Who's who below: **DevOps** sets up GCP and runs the scripts (not ours). **Agents team** is the
existing-agents team ([questions-for-teams.md](questions-for-teams.md), Message 1). **HR** is
Pratishtha, cc Shweta (Message 2). **Us** means we fill it in ourselves.

## 1. GCP project and services: DevOps

| Key | What it is | Who | Status |
|---|---|---|---|
| `GCP_PROJECT` | Staging project ID, e.g. `bigstep-onboarding-staging` | DevOps | ☐ |
| `GCP_REGION`, `VERTEX_LOCATION` | `asia-south1` | default | ☑ |
| `ARTIFACT_REPO` | `onboarding` | default | ☑ |
| `RUNTIME_SERVICE_ACCOUNT` | Orchestrator's SA (`setup-iam.sh` makes it) | DevOps | ☐ |
| `AGENT_SERVICE_ACCOUNT` | Agent's SA (empty = runtime SA) | DevOps | ☐ optional |
| `INVOKER_SERVICE_ACCOUNT` | SA that Scheduler, Tasks and Pub/Sub call with | DevOps | ☐ |
| `CLOUDSQL_INSTANCE` | `<project>:asia-south1:onboarding-staging` (`setup-db.sh` makes it) | DevOps | ☐ |
| `DB_NAME`, `DB_USER`, `DB_PASSWORD_SECRET`, `DB_TIER`... | Defaults are fine; `setup-db.sh` generates the password into the secret | default | ☑ |
| `TASKS_QUEUE`, `PUBSUB_EVENTS_*` | Defaults are fine | default | ☑ |

## 2. Google Workspace and the shared Chat app: Agents team

These come from how the HR Assistant app is already set up. We reuse it; we don't make a new one.

| Key | What it is | Who | Status |
|---|---|---|---|
| `WORKSPACE_SERVICE_ACCOUNT_EMAIL` | The shared SA with domain-wide delegation | Agents team | ☐ |
| `WORKSPACE_IMPERSONATE_USER` | Mailbox the agent sends from, e.g. a staging HR test mailbox | Agents team + HR | ☐ |
| `WORKSPACE_ADMIN_USER` | Admin user for Directory calls (ONB-024 account) | Agents team / IT | ☐ |
| `CHAT_APP_SA` | SA the Chat app is bound to (their `CHAT_APP_SA`) | Agents team | ☐ |
| `CHAT_APP_ID` | `onboarding`, the value our buttons carry | default | ☑ |
| `CHAT_ROUTER_URL` | Router's `/chat` URL (their `SHARED_CHAT_ENDPOINT`) | Agents team | ☐ |
| `CHAT_ROUTER_SERVICE_ACCOUNT` | Router's SA; the only caller allowed on `/chat/actions` and `/chat/peer` | Agents team | ☐ |

Also ask them to confirm the two assumed formats: the `/chat/peer` event shape and the HRMS routes
(Message 1, points 3 and 5).

## 3. HRMS: Agents team (HRMS owners)

Empty is fine for a first staging run: ONB-052, 054 and 062 just wait with "missing HRMS_BASE_URL".

| Key | What it is | Who | Status |
|---|---|---|---|
| `HRMS_BASE_URL` | Staging HRMS base URL | Agents team | ☐ |
| `HRMS_KEY_SECRET` | *Name* of the Secret Manager secret with the internal key (DevOps stores the key) | Agents team → DevOps | ☐ |
| `HRMS_KEY_HEADER` | Header the key goes in; `X-Internal-Key` until confirmed | Agents team | ☐ confirm |

## 4. Dashboard (IAP): DevOps + us

| Key | What it is | Who | Status |
|---|---|---|---|
| `DASHBOARD_URL` | Dashboard's staging URL (after the first deploy) | DevOps | ☐ |
| `DASHBOARD_ACCESS` | `user:` emails allowed through IAP: only us and testers | Us | ☐ |
| `DASHBOARD_ADMINS` | Emails with HR rights before the people table is filled | Us | ☐ |

## 5. People: HR (use test addresses on staging)

On staging, point every role at a test mailbox or one of ours, so nothing reaches the real person.
The real addresses are needed only for production.

| Key | Used for | Who |
|---|---|---|
| `EMAIL_PRATISHTHA` | Daily summary, drafts, late alerts, **failed-message alerts** | HR |
| `EMAIL_SHWETA` | Weekly summary, decisions, 2+ days late | HR |
| `EMAIL_NIRANJAN` | Background checks, serious problems, monthly | HR |
| `EMAIL_VIDIT` | Monthly report, vision session | HR |
| `EMAIL_AKASH` | IT: laptop, System Usage session | HR / IT |
| `EMAIL_PARTAP` | Admin: laptop dispatch, health card | HR |
| `EMAIL_APURVA`, `EMAIL_BALRAM`, `EMAIL_PRADEEP`, `EMAIL_NITISH` | Induction sessions | HR |
| `EMAIL_ABHISHEK_TANWAR` | Medical insurance | HR |
| `EMAIL_PAYROLL` | Copied on the UAN email (ONB-040) | HR |

## 6. Chat spaces, sheets, Drive folders: HR (test copies on staging)

| Key | What it is | Who |
|---|---|---|
| `CHAT_SPACE_TEAM_OFFICIAL`, `_CHEER_UP_SOULS`, `_AI_UPDATES`, `_RECOGNITIONS`, `_CELEBRATION`, `_VTS_TEAM`, `_OFFICE_CREW` | `spaces/XXXX` of a **test** space each (ONB-025, 026) | HR names the spaces; we make test ones |
| `SHEET_MASTER_ID` | Recruiter master sheet (ONB-001): copy | HR |
| `SHEET_RESOURCE_MANAGEMENT_ID` | ONB-014, 027: copy | HR |
| `SHEET_ANNIVERSARY_ID`, `SHEET_BIRTHDAY_ID`, `SHEET_ORDER_ID` | ONB-036: copies | HR |
| `DRIVE_BACKGROUND_CHECK_FOLDER_ID` | ONB-058 | HR (test folder) |
| `DRIVE_IDENTITY_PHOTOS_FOLDER_ID` | ONB-019, private | HR (test folder) |
| `DRIVE_JOINER_DOCUMENTS_FOLDER_ID` | ONB-010 upload folders | HR (test folder) |
| `DRIVE_TEMPLATES_FOLDER_ID` | Letters, agreements, training-plan template | HR |

Every copy and test folder has to be shared with `WORKSPACE_SERVICE_ACCOUNT_EMAIL`'s impersonated user.

## 7. Turning sends on (later, not now)

| Key | Staging value |
|---|---|
| `ONBOARDING_ENABLED` | `true` |
| `ONBOARDING_SEND_ENABLED` | `false` until shadow logs look right |
| `ONBOARDING_PILOT_ALLOWLIST` | Test addresses only, never `*` |

## What to send to whom (short)

- **DevOps:** section 1 and `DASHBOARD_URL`, plus storing the HRMS key in Secret Manager. Hand
  them [STAGING.md](STAGING.md).
- **Agents team:** sections 2 and 3 (already in Message 1).
- **HR:** sections 5 and 6: which test mailbox, spaces and sheet copies to use (add to Message 2).
- **Us:** `DASHBOARD_ACCESS`, `DASHBOARD_ADMINS`, making the test Chat spaces.
