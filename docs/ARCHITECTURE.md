# BigStep HR Onboarding Agent: Architecture

Status: **Draft v2** (11-Dec-2026). Reworked after the manager's review so it matches the existing
Gemini agents (1:1 Connect, gifting, HR agent): the same Chat app, identity setup and deploy process.

Sources: `BigStep HR AI Agent - Onboarding Automation.pdf` (the requirement: *what*) and
`BigStep_HR_Onboarding_Task_Tracker_v2.pdf` (the detailed spec: *how and when*).

> **TBC** marks a detail we must copy from the existing agents' code (route names, payload
> shapes, env var formats). We match those instead of inventing new ones.

---

## 0. What changed from v1

| Area | v1 | v2 (now) |
|---|---|---|
| Shape | One app | **Two Cloud Run services:** `onboarding-orchestrator` and `onboarding-agent` |
| AI | Claude (Anthropic) | **Google ADK + Gemini on Vertex** (`gemini-3.5-flash-lite`), so one AI provider |
| AI output | Free-text drafts | **Fixed JSON schemas only**, one agent per job, with the same scope floor as the other agents |
| Scheduling | In-app loop every 5 minutes | **Cloud Scheduler** for sweeps and reports, **Cloud Tasks** for exact per-joiner times |
| Chat | New integration | **Shared "BigStep - HR Assistant" Chat app** through the 1:1 router (`app=onboarding`) |
| Approvals | Dashboard plus email links | **Chat cards** (Approve / Edit / Reject); the dashboard becomes a secondary view |
| HRMS | Optional external API | **HRMS internal API** `/internal/onboarding/*`, reusing the HR agent's employee-create endpoints |
| Safety switch | `DRY_RUN` | **`ONBOARDING_ENABLED`, `ONBOARDING_SEND_ENABLED`** (both off by default) plus a **pilot allowlist** |
| Secrets | `.env` | **Secret Manager**; `deploy.sh` with a git-ignored `deploy.env` |
| Kept from v1 | | Outbox + dispatcher (quiet hours 8 PM to 9 AM, max 3 a day, retries), audit and message log, human approval of every draft, PostgreSQL (now on **Cloud SQL**) |

---

## 1. Requirements (unchanged)

### 1.1 Functional
| # | The system must... | Source |
|---|---|---|
| F1 | Hold many joiners at once, each with a profile (DOJ, work mode, VTS / fresher / senior / Finance-HR flags, manager, buddies...) | Tracker: Joiner Profile |
| F2 | Create the joiner's task list from the task catalog, keeping only the tasks that apply to them | Tracker: Task Tracker |
| F3 | Work out due dates from the offer date or the DOJ, skipping weekends and holidays | Tracker: Date rules |
| F4 | Do the agent's part of each task: email, Chat, Calendar, Sheets, Chat spaces, HRMS | PDF: stage tables |
| F5 | Draft text with the AI; a person approves it before it is sent | PDF: "Agent prepares, a person approves" |
| F6 | Record decisions (Approve / Hold / Reject, Match / Mismatch, Yes / No) | PDF: "A person decides" |
| F7 | Escalate late steps: due date, 1 day late, 2 days late, plus serious problems | RULE-02, RULE-03 |
| F8 | New-joiner messages: at most 3 a day, none between 8 PM and 9 AM | RULE-01 |
| F9 | Reports: live tracker, daily summary, readiness check, weekly summary, monthly report | RPT-01..05 |
| F10 | Understand joiner replies in Chat and answer or route them, within scope | Manager review |

### 1.2 Non-functional
| Concern | Target |
|---|---|
| Scale | ~5-30 joiners a month, ~2,000 active task rows, a few hundred messages a day |
| Correctness | Never send twice; never send in quiet hours; **every step safe to run twice** |
| Safety | Shadow mode first (send flag off), then a pilot allowlist, then everyone |
| Audit | Every action, approval, AI call and message is logged |
| Runtime | Cloud Run scales to zero, so **no long-running loops**: all work arrives as HTTP requests |

---

## 2. High-level design

```
Cloud Scheduler ──┐                                   ┌─► onboarding-agent (ADK + Gemini, Vertex)
Cloud Tasks ──────┤                                   │     drafts · replies · summaries (JSON only)
Chat router ──────┼─► onboarding-orchestrator ────────┼─► Cloud SQL (joiners, tasks, outbox, audit)
Workspace Events ─┘   (FastAPI, Cloud Run)            └─► Gmail · Calendar · Chat · Drive/Sheets · Admin · HRMS API
 → Pub/Sub
```

### 2.1 Service 1: `onboarding-orchestrator` (FastAPI on Cloud Run)
It owns **all decisions and all state**: catalog, engine, approvals, outbox, dispatcher, reports, audit.

| Route | Called by | Auth | Purpose |
|---|---|---|---|
| `POST /jobs/sweep` | Cloud Scheduler (e.g. every 15 min, working hours) | OIDC | Evaluate open tasks: due dates, health, escalation; write outbox rows; enqueue Cloud Tasks |
| `POST /jobs/reports/{daily,readiness,weekly,monthly}` | Cloud Scheduler: 09:30 daily, 17:00 readiness, Monday 10:00, first working day | OIDC | Build the report (summary text from the agent) and send it |
| `POST /tasks/run` | Cloud Tasks | OIDC | One exact-time step for one joiner (8:00 welcome, 9:30 laptop check, 4:00 PM checklist) |
| `POST /tasks/dispatch/{outbox_id}` | Cloud Tasks | OIDC | Send one outbox message after the safety checks |
| `POST /chat/actions` | 1:1 Chat router (card buttons with `app=onboarding`) | router auth (TBC) | `ob_approve`, `ob_hold`, `ob_reject`, `ob_edit`, `ob_yes`, `ob_no`, `ob_match`, `ob_mismatch`, `ob_done` |
| `POST /chat/peer` (TBC) | Router, through `PEER_MESSAGE_URLS` | router auth (TBC) | @mentions of the onboarding assistant |
| `POST /events` | Pub/Sub push (Workspace Events) | OIDC | Joiner replies in Chat → reply agent → answer or route |
| `GET /` dashboard | HR (secondary view) | Google sign-in (IAP or OAuth) | Every joiner, every step, late items |
| `GET /healthz` | Cloud Run | none | Liveness |

### 2.2 Service 2: `onboarding-agent` (Google ADK + Gemini on Vertex)
- Model `gemini-3.5-flash-lite` on Vertex AI, using the service's own service account (no API key).
- **Private** Cloud Run service; only the orchestrator may call `POST /invoke`, with an OIDC token.
- **One agent per job, fixed JSON output only:**

| Agent | Input | Output schema |
|---|---|---|
| `drafter` | template id, joiner facts, tone | `{subject, body}` |
| `reply` | joiner message, joiner context | `{scope, intent, reply}` |
| `summarizer` | report data (counts, late items) | `{headline, body}` (proposed; TBC with the team) |

- **Scope floor, the same as the other agents:** `scope ∈ IN_SCOPE | OUT_OF_SCOPE | PROMPT_INJECTION`.
  Off-topic or injection gets a **fixed text** reply, and every field has a length cap.
- **The model never picks recipients or actions.** `intent` comes from a fixed list per task in the
  catalog; the orchestrator maps it to an action. Anything off the list is treated as `OUT_OF_SCOPE`.
- The orchestrator **validates every response against the schema**. An invalid response is retried
  once, then falls back to a fixed template or to HR, and is logged.

### 2.3 Main flows

**A. New joiner:** HR adds the joiner (dashboard, or a sync from the master sheet). The orchestrator
creates the task instances and due dates and writes an audit event. Nothing is sent yet.

**B. Sweep (Cloud Scheduler → `/jobs/sweep`):** for each open task the engine returns Actions. Each
Action is written to the outbox with a **unique key** (once-only flag), for example
`j42|ONB-010|reminder|2026-12-28`. A duplicate key is ignored. For each new row a Cloud Task is
enqueued for its `send_after` time, named after the key, so a second enqueue is rejected too.

**C. Exact times (Cloud Tasks → `/tasks/run`):** when a joiner is created, Cloud Tasks are scheduled
for fixed-time steps (8:00 welcome, 9:30 laptop check). Each run checks its once-only flag first.

**D. Dispatch (`/tasks/dispatch/{id}`):**
1. Return straight away if the row is already finished (safe to run twice). A row left in `sending`
   (the instance died mid-send) becomes `failed` for HR to check; it is never resent blindly.
2. If `ONBOARDING_ENABLED` is off, leave the row pending (the sweep picks it up later). If the joiner
   is no longer active, the row is `cancelled`.
3. Messages **to the joiner** only: quiet hours (8 PM to 9 AM) or the 3-a-day limit reached:
   re-enqueue for the next allowed slot. A per-joiner lock keeps the count right when two go at once.
4. If `ONBOARDING_SEND_ENABLED` is off (shadow mode), log what would be sent (`shadowed`) and stop.
   Shadow mode covers every joiner, and shadowed rows count toward the daily limit.
5. Sending is on but the joiner isn't in the pilot (`pilot` flag or the allowlist): `skipped`.
6. Mark the row `sending` and commit, then send, write the message log, mark it `sent`.
7. A definite provider error: back to pending and answer 503, so Cloud Tasks retries with backoff;
   after `DISPATCH_MAX_ATTEMPTS` the row is `failed` and HR is alerted. An unclear error (timeout)
   is `failed` at once, because we can't tell whether it was sent.

The sweep also picks up any row that is overdue but not sent, as a safety net.

**E. Approval (Chat card):**
1. The orchestrator calls `drafter` and gets `{subject, body}`.
2. It sends an approval **card** to the approver through the HR Assistant app, with buttons
   `ob_approve`, `ob_edit`, `ob_reject` (plus `ob_hold` for the background check).
3. The 1:1 router forwards the click to `/chat/actions` (fail-closed: unknown app or action name is dropped).
4. On approve, the next step (for example, sending to the joiner for signature) goes into the outbox.

**F. Joiner replies (Workspace Events → Pub/Sub → `/events`):** the orchestrator calls `reply`. If
`IN_SCOPE` with a known intent, the matching action runs (for example "laptop arrived = yes" closes
ONB-017). Otherwise the joiner gets the fixed text and HR is told if needed.

**G. HRMS:** ONB-052 (HRMS account), ONB-054 (goals / Balanced Scorecard) and ONB-062 (probation)
call new HRMS routes `/internal/onboarding/*` with their own key from Secret Manager. Employee
creation **reuses the HR agent's existing endpoints**; nothing is duplicated.

---

## 3. Data model (Cloud SQL, PostgreSQL)

```
people          id, name, email, chat_user_id, roles[]
joiners         id, name, emp_code, offer_accepted_on, doj, work_mode,
                is_vts, is_fresher, is_senior (nullable), is_finance_hr,
                manager_id, mentor_id, domain_owner_id, recruiter_id,
                hr_buddy_id, work_buddy_id, laptop_type, seat, pilot (bool), status
task_instances  id, joiner_id, task_code, catalog_version, applicable, due_on,
                status, completed_at, completed_by, approval_status
                UNIQUE (joiner_id, task_code)
approvals       id, task_instance_id, approver_id, kind, draft JSONB, card_message_id,
                decision, decided_by, decided_at
outbox          id, idempotency_key UNIQUE, joiner_id, task_instance_id, channel,
                recipient, payload JSONB, send_after, status, attempts, last_error,
                cloud_task_name, sent_at
message_log     id, outbox_id, joiner_id, channel, recipient, sent_at, shadow (bool)
ai_calls        id, agent, input_hash, output JSONB, scope, valid (bool), latency_ms, at
audit_log       id, at, actor, entity, entity_id, event, data JSONB
holidays        date, name
job_runs        id, job, period_key UNIQUE, status, at     -- once-only flag per sweep/report
```
Schema changes go through Alembic migrations.

---

## 4. Identity, configuration and deploy

**One service account with domain-wide delegation**, limited to the scopes we need:

| Scope | For |
|---|---|
| Gmail send | joining pack, reminders, reports |
| Calendar | session invites, calls |
| Chat | cards and messages through the HR Assistant app; adding joiners to spaces |
| Drive | photo folder, background-check report, documents |
| Admin Directory | job title, manager, team (ONB-027) |
| **Sheets (to confirm)** | Resource Management, anniversary, birthday and order sheets (ONB-014, 027, 036). Not in the review's list; Drive scope alone may not be enough for cell updates. |

**Flags (all off by default):**

| Flag | Effect |
|---|---|
| `ONBOARDING_ENABLED` | Off: the orchestrator only records state; no jobs act |
| `ONBOARDING_SEND_ENABLED` | Off: **shadow mode**, everything runs and is logged but nothing is sent |
| `ONBOARDING_PILOT_ALLOWLIST` | Only these joiners get real messages once sending is on |

**Deploy:** `deploy.sh` builds and deploys both Cloud Run services, Cloud Scheduler jobs, the Cloud
Tasks queue and the Pub/Sub push subscription, reading non-secret settings from a git-ignored
`deploy.env`. Secrets (Cloud SQL password, HRMS internal key) live **only in Secret Manager**. The
local `.env` is for development against stubs.

**Tests:** every Google client, the HRMS client, Cloud Tasks and the agent's `/invoke` are stubbed. The
engine is tested against the tracker PDF's own dates for the example joiner (DOJ 04-Jan-2027).

---

## 5. Repository layout

```
onboarding-agent/                     # one repo, two services
├── deploy.sh
├── deploy.env.example                # copy to deploy.env (git-ignored)
├── config/
│   ├── tasks.yaml                    # task catalog: owner, timing, actions, allowed intents
│   ├── rules.yaml                    # escalation, quiet hours, cap, report times
│   └── holidays.yaml
├── orchestrator/                     # service 1
│   ├── pyproject.toml
│   ├── Dockerfile
│   ├── migrations/                   # Alembic
│   ├── src/onboarding_orchestrator/
│   │   ├── main.py                   # FastAPI app
│   │   ├── settings.py
│   │   ├── routes/                   # jobs, tasks, chat, events, dashboard
│   │   ├── catalog/                  # YAML schema + loader
│   │   ├── engine/                   # calendar, due dates, applicability, health, escalation, planner
│   │   ├── approvals/                # Chat cards + decisions
│   │   ├── messaging/                # outbox, policy (quiet hours, cap), dispatcher
│   │   ├── clients/                  # gmail, calendar, chat, drive, sheets, directory, hrms, agent, cloud_tasks
│   │   ├── reports/
│   │   └── db/
│   └── tests/
└── agent/                            # service 2
    ├── pyproject.toml
    ├── Dockerfile
    ├── src/onboarding_agent/
    │   ├── main.py                   # /invoke
    │   ├── agents/                   # drafter, reply, summarizer (ADK)
    │   ├── schemas/                  # JSON schemas for each output
    │   └── scope.py                  # scope floor, fixed texts, length caps
    └── tests/
```

---

## 6. Trade-offs

| Decision | Chosen | Alternative | Why |
|---|---|---|---|
| Services | Orchestrator + agent | One app | Same shape as the existing agents; the AI is isolated and swappable |
| AI provider | Gemini on Vertex | Claude | One provider across BigStep agents; no API key (service-account auth) |
| AI freedom | Fixed JSON, intents from a list | Free-form tool use | The model can't choose who gets what; easy to test and audit |
| Scheduling | Cloud Scheduler + Cloud Tasks | In-app loop | Cloud Run scales to zero; exact per-joiner times |
| Sending | Outbox + dispatcher | Send directly | No double sends, quiet hours and cap in one place |
| Chat | Shared HR Assistant app | New Chat app | One assistant for employees; reuses the router and identity |
| Database | Cloud SQL (Postgres) | Firestore | Relational tracker data, unique constraints, reporting queries |

---

## 7. Task count: 62 or 67

The onboarding PDF says 67 steps and its summary adds up to 67 (29 + 10 + 26 + 2), but its stage
tables list only **62** steps by name. The tables also disagree with the summary by kind of help
(Agent does it 31 not 29, Prepares/approves 9 not 10, Person does/agent reminds 20 not 26).
So 5 steps are counted but never described. The tracker keeps them as placeholders ONB-063 to
ONB-067 (Open Question #1). We build the 62 named steps; HR names the other 5 or confirms the
summary is wrong, and they are added to `tasks.yaml` with no code change.

---

## 8. To confirm with the team that owns the existing agents
- The 1:1 router's forwarding contract for `app=onboarding` (payload shape and auth).
- `PEER_MESSAGE_URLS` format and the route name we should expose.
- The exact scope-floor fixed texts and length caps used today.
- The HR agent's employee-create endpoints and how `/internal/*` keys are issued.
- Whether the shared service account already has the Sheets scope.
