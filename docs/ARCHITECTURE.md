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
| F8 | New-joiner messages: at most 3 a day (calendar invites don't count), none between 8 PM and 9 AM | RULE-01 |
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
| `POST /jobs/sweep` | Cloud Scheduler (every 15 min, 9:00–19:59 on weekdays; `schedule.sweep` in `config/rules.yaml`) | OIDC | Evaluate open tasks: escalation ladder and `follow_up` rules; write outbox rows; enqueue Cloud Tasks |
| `POST /jobs/reports/{daily,readiness,weekly,monthly}` | Cloud Scheduler: 09:30 daily, 17:00 readiness, Monday 10:00, first working day (call every day; the route decides) | OIDC | Build the report (`reports/`) and queue it once per day / week / month; `not_due` on other days |
| `POST /jobs/sync-joiners` | Cloud Scheduler (hourly, working hours) | OIDC | New rows of the recruiter's master sheet (`SHEET_MASTER_ID`) with a joining date today or later become joiners (`joiners/sheet_sync.py`); existing joiners and past joiners are never touched; unreadable rows are reported by row number |
| `GET /api/reports/{kind}?on=` | Dashboard | IAP, staff | What the report says (or would say on `on`), without sending |
| `POST /tasks/run` | Cloud Tasks | OIDC | One exact-time step for one joiner (10:00 welcome, 10:30 laptop check, 3:00 PM checklist) |
| `POST /tasks/dispatch/{outbox_id}` | Cloud Tasks | OIDC | Send one outbox message after the safety checks |
| `POST /chat/actions` | 1:1 Chat router (card buttons with `app=onboarding`) | OIDC, only `CHAT_ROUTER_SERVICE_ACCOUNT` | Raw Chat add-on click event (as the HR agent gets it); the answer replaces the card. `ob_approve` / `ob_hold` / `ob_reject` decide an approval (only a person holding the approver role); `ob_yes` / `ob_no` / `ob_match` / `ob_mismatch` record a task answer; `ob_done` completes a task; `ob_edit` waits for the agent. The router's allowlist for `onboarding` must list the same `fn` names |
| `/api/approvals` | Dashboard | IAP, staff | Pending approvals (incl. on hold); `POST /{id}/decision` approve / hold / reject |
| `POST /chat/peer` (TBC) | Router, through `PEER_MESSAGE_URLS` | router auth (TBC) | @mentions of the onboarding assistant |
| `POST /events` | Pub/Sub push (Workspace Events) | OIDC | Joiner replies in Chat → reply agent → answer or route |
| `POST /chat/peer` | 1:1 Chat router (`PEER_MESSAGE_URLS`: @mentions, hand-overs from other agents) | OIDC, only `CHAT_ROUTER_SERVICE_ACCOUNT` | Raw Chat event (add-on or Chat app shape), answered like `/events` (once only, reply through the outbox); always `200 {}`. **Assumed contract** until the existing-agents team confirms it (`messaging/peer.py`) |
| `GET /` dashboard, `/preview`, `/api/tasks` | HR (secondary view) | IAP, staff | Every joiner, every step, late items |
| `GET /api/me` | Dashboard | IAP, staff | Who is signed in and whether they are HR (to hide HR-only buttons) |
| `GET /healthz` | Cloud Run | none | Liveness |
| `/api/joiners` (+ `/{id}/tasks/{code}`, `/outcome`, `/session`, `/people`) | Dashboard | IAP, staff | Joiners, task status, answers, session times; `manager_id`, `mentor_id` ... assign people; `/people` lists who fills each role and what is `missing` |
| `POST /api/joiners/{id}/background-check` | Dashboard (Ongrid later) | IAP, staff | `{report_file_id, summary, concerns}` for ONB-003: kept on the task; `concerns: true` records `concern_found` (alerts Shweta and Niranjan); ONB-002 is marked done |
| `GET /api/joiners/{id}/actions` | Dashboard | IAP, staff | Every agent action of the joiner: `due` / `scheduled` / `waiting` (with the reason, e.g. `missing link_handbook`, `waiting for ONB-005`) / `ran` / `missed` / `done` |
| `/api/people` | Dashboard | IAP, staff | Staff: name, email, Chat ID, fixed roles (`pratishtha`, `akash` ...). Chat ID set = messages by Chat |

### 2.2 Service 2: `onboarding-agent` (Google ADK + Gemini on Vertex)
- Model `gemini-3.5-flash-lite` on Vertex AI, using the service's own service account (no API key).
- **Private** Cloud Run service; only the orchestrator may call `POST /invoke`, with an OIDC token.
- **One agent per job, fixed JSON output only:**

| Agent | Input | Output schema | Checked before it leaves the service | Used for |
|---|---|---|---|---|
| `drafter` | task, the template's subject and body, tone, facts | `{scope, subject, body}` | every link and email address of the input kept, none added | every `draft` action: the approver decides on the agent's wording (`draft.written_by`, the template's text kept in `draft.template`) |
| `reply` | joiner message, facts, offered intents | `{scope, intent, reply}` | intent is one offered or none; no links; not `IN_SCOPE` → fixed reply | joiner replies (flow F, `messaging/replies.py`) |
| `summarizer` | report kind, subject, body | `{scope, headline, body}` | every number it writes is in the report | a short summary on top of each report |

- **Scope floor, the same as the other agents:** `scope ∈ IN_SCOPE | OUT_OF_SCOPE | PROMPT_INJECTION`.
  Off-topic or injection gets a **fixed text** reply, and every field has a length cap.
- **The model never picks recipients or actions.** `intent` comes from a fixed list per task in the
  catalog; the orchestrator maps it to an action. Anything off the list is treated as `OUT_OF_SCOPE`.
- **Every answer is parsed into its schema and checked** (table above) by the agent service. A
  failure is retried once; then `/invoke` answers `ok: false` and the orchestrator keeps its fixed
  text. Obvious injection ("ignore previous instructions" ...) is caught before the model is called.
- ADK: one `LlmAgent` per job with `output_schema`, no history (`include_contents="none"`), no tools,
  no transfer, temperature 0.2; a fresh in-memory session per call (`agent/src/onboarding_agent/model.py`).
- Orchestrator side (`clients/agent.py`): calls only when `AGENT_URL` is set and
  `USE_STUB_CLIENTS=false`; each call is logged in `ai_calls` (input hash, not the input); an
  unreachable or refusing agent never blocks a sweep or a report.

### 2.3 Main flows

**A. New joiner:** HR adds the joiner on the dashboard, or the recruiter's row in the master sheet is picked up by `/jobs/sync-joiners`. The orchestrator
creates the task instances and due dates and writes an audit event. Nothing is sent yet.

*A joiner added late* (after some steps were already due: existing joiners at rollout, or a row
added to the master sheet late). `joiners.tracked_from` is the day the agent took the joiner on.
The API and the sheet sync set it to the day the joiner is added; HR can set an earlier day.
A step due before it is HR's to settle (`before_agent` in `joiners/service.py`):
- no ladder and no day-based follow-ups for it (flow B), and no agent action (flow H: state
  `earlier`, "Left to HR" on the joiner page). Answer alerts and session reminders still go.
- the steps that depend on it do not wait for it, and it is left out of group sessions and the
  group welcome post.
- Pratishtha gets **one** list of these steps that are still open (key
  `j<id>|catch_up|<tracked_from>|<email>`), instead of one late reminder per step.
- The joiner page shows an "Added late" card. Its "Let the agent do them too" button sets
  `tracked_from` to null, and the agent then covers the whole plan, late reminders included.

Found in the local shadow run on 2026-12-17: before this rule, 3 test joiners added late made
225 messages in one sweep (83 to Pratishtha, 69 to Shweta), and a joiner a month into the job got
the pre-joining reminders. With it: 47 messages (11 to Pratishtha, 2 to Shweta), and nothing old to
the joiner.

**B. Sweep (Cloud Scheduler → `/jobs/sweep`, `messaging/reminders.py`):** for each active joiner and
each open, applicable task, work out what is due *now* from `escalation` in `config/rules.yaml` (RULE-02: owner on the
due date, + Pratishtha at 1 working day late, Pratishtha + Shweta at 2+) and the task's `follow_up`
list in `config/tasks.yaml` (days after sent, days before joining, on the due date, every N days,
before a booked session, on an answer). Each message is written to the outbox with a **unique key**
(once-only flag), for example `j42|ONB-002|follow_up:0:days_after_sent|2026-12-08|joiner@gmail.com`.
A duplicate key is ignored. For each new row a Cloud Task is enqueued for its `send_after` time,
named after the row and time, so a second enqueue is rejected too.

- Day-based reminders are queued from `reminder_time` (10:00 IST, `config/rules.yaml`); a missed day is not caught up.
- RULE-04 (`last_days_before_joining`, HR 2026-12-15): in the last 3 **working** days before joining
  (a Monday joiner: Wednesday to Friday), the `every_days`
  reminders of pre-joining tasks (stages 1 and 2) come twice as often (every 2 days becomes daily,
  never more than once a day).
- Reminders before a booked session are `exempt` (see C): held by the cap, they would arrive after it.
  A task the agent finishes by sending the invite (ONB-041, 042, 043, 059) still gets its session
  reminder after it is done; other tasks only while open.
- Group sessions and the group welcome post (see H): staff get **one** reminder per occasion for the whole group (same
  session time, or same due date), naming everyone in it, key `grp|<code>|<rule>|<occasion>|<email>`.
- An answer alert with `after_minutes` on a timed step counts from the step's time: the laptop
  alert goes 2 hours after the 10:30 check, at 12:30 (confirmed 2026-12-15).
- Recipients: the joiner by email (personal, work email from the joining date); per-joiner people
  from `joiners.*_id`; fixed staff from `people.roles`, falling back to `EMAIL_<ROLE>`. Staff with a
  `chat_user_id` get Chat, others email. A role nobody fills is listed as `unresolved` and audited.
- Answers come from `PUT /api/joiners/{id}/tasks/{code}/outcome` (one of the task's `outcomes`) and
  session times from `PUT .../session`; the next sweep sends their alerts and reminders.

**C. Exact times (Cloud Tasks → `/tasks/run/{joiner}/{code}?at=`, `messaging/actions.py`):** the
sweep books a Cloud Task for each fixed-time step (tasks with a `time`: ONB-016 welcome 10:00, ONB-017
laptop check 10:30, ONB-038 checklist 15:00; HR moved them on 2026-12-15 from the PDF's 8:00, 9:30 and 4:00 PM) up to 36 hours ahead, and runs a step itself if its
time has passed (a lost Cloud Task). Each run:
1. Does nothing if the step no longer matches (joiner not active, task done, or `at` is no longer
   the planned time because the joining date moved), and runs once (`job_runs` row).
2. More than 2 hours late it is recorded as `missed` and not sent.
3. Runs the task's `actions` like the sweep does (flow H): ONB-016 sends the welcome and completes,
   ONB-017 asks yes / no, ONB-038 is a draft for Pratishtha to approve first.

Rows to the joiner are `exempt`: they skip quiet hours and the daily cap while
`fixed_time_exempt: true` in `config/rules.yaml` (on), so the cap never pushes a timed step to the next
day. They still count toward the 3. HR's times are outside quiet hours anyway.

**D. Dispatch (`/tasks/dispatch/{id}`):**
1. Return straight away if the row is already finished (safe to run twice). A row left in `sending`
   (the instance died mid-send) becomes `failed` for HR to check; it is never resent blindly.
2. If `ONBOARDING_ENABLED` is off, leave the row pending (the sweep picks it up later). If the joiner
   is no longer active, the row is `cancelled`.
3. Messages **to the joiner** only: quiet hours (8 PM to 9 AM) or the 3-a-day limit reached:
   re-enqueue for the next allowed slot. A per-joiner lock keeps the count right when two go at once.
   Calendar invites neither count toward the limit nor wait for it (HR, 2026-12-15).
   On the joining day a message to the joiner also waits until the welcome (ONB-016) is out, so the
   welcome always comes first. Timed rows don't wait, and after 2 hours (welcome missed) nothing does.
4. If `ONBOARDING_SEND_ENABLED` is off (shadow mode), log what would be sent (`shadowed`) and stop.
   Shadow mode covers every joiner, and shadowed rows count toward the daily limit.
5. Sending is on but the joiner isn't in the pilot (`pilot` flag or the allowlist): `skipped`.
6. Mark the row `sending` and commit, then send, write the message log, mark it `sent`.
7. A definite provider error: back to pending and answer 503, so Cloud Tasks retries with backoff;
   after `dispatch_max_attempts` (`config/rules.yaml`) the row is `failed` and HR is alerted. An unclear error (timeout)
   is `failed` at once, because we can't tell whether it was sent.
8. Every `failed` row, whatever the cause, queues an alert to Pratishtha (`ALERT_ROLE` in
   `messaging/dispatcher.py`) through the outbox: Chat if she has a Chat ID, otherwise email. The
   alert says what it was, who it was for, and why it failed. It goes once per row (key
   `alert|send_failed|<row>|<address>`), is not tied to the joiner, so pilot and withdrawal checks
   don't hold it back, and still obeys shadow mode. If an alert fails, it is only logged, so alerts
   never loop. If nobody is set up for the role, the failure is logged only.

The sweep also picks up any row still pending 10 minutes after its send time (a lost Cloud Task)
and gives it a new Cloud Task, as a safety net.

**E. Approval (Chat card):**
1. The orchestrator calls `drafter` and gets `{subject, body}`.
2. It sends an approval **card** to the approver through the HR Assistant app, with buttons
   `ob_approve`, `ob_edit`, `ob_reject` (plus `ob_hold` for the background check).
3. The 1:1 router forwards the click to `/chat/actions` (fail-closed: unknown app or action name is dropped).
4. On approve, the next step (for example, sending to the joiner for signature) goes into the outbox.

**F. Joiner replies (Workspace Events → Pub/Sub → `/events`, `messaging/replies.py`):** only a new
Chat message from a person whose Chat id is a joiner's is read; each message is handled once
(`job_runs` key `evt|<message name>`). The orchestrator calls `reply` with the message, a few facts
and the intents it may name: one per answer of each open task whose `question` goes to the joiner
(`onb_017.yes` = "Check the laptop has arrived: yes"). If `IN_SCOPE` with an offered intent, the
task's answer is recorded as if the joiner had pressed the button (for example "laptop arrived =
yes" closes ONB-017) and the joiner gets the agent's reply. Otherwise (no intent, off-topic,
injection, agent unavailable) the joiner gets the agent's fixed text or our own fallback, and
Pratishtha gets the message to follow up. Replies go through the outbox like any message to a
joiner (shadow mode, quiet hours, cap, pilot list). Not ours or not a message: 204; an error: 500,
so Pub/Sub retries.

**H. Agent actions (`config/tasks.yaml` `actions`, `messaging/actions.py`, run by the sweep):** each
task the agent does has a list of actions. Kinds: `message`, `question` (answer buttons in Chat),
`collect` (HR fills joiner fields), `draft` (approval first; `sign: true` then waits for Signed),
`calendar` (asks the owner for a time, or uses `default_time`, then books the invite),
`chat_post` (an approved draft into a space), `chat_spaces` (adds the joiner to company spaces;
`only: vts / wfo`), `chat_space` (creates one), `sheet_row`, `directory`, `drive_save`.
1. Timing: the task's due date minus `lead_days`, at `reminder_time` (or the task's `time`);
   undated tasks use `doj_offset`. An action waits while a `depends_on` task is open.
2. Texts are in `config/messages.yaml` (templates and HR's links). A placeholder with no value
   (`{link_handbook}` empty, no buddy assigned, no birth date) makes the action **wait and say
   why** (`GET /api/joiners/{id}/actions`); nothing is sent with a hole in it.
3. Each action runs once (`job_runs` key `act|j<id>|<code>|<index>|<phase>`); what it writes goes to
   the outbox like any message, so quiet hours, shadow mode and the pilot list apply to all of it.
4. A task is finished by its `done_when`: `sent` (every action ran), `answer` (one of
   `done_outcomes`), `fields` (the collected fields are filled), `approved`, `signed` or `done`
   (the person presses Done). `on_approve_set: {is_senior: true}` sets a joiner flag from a decision.
5. **Group sessions** (`calendar` with `shared: true`: ONB-041 Vidit, ONB-042 Shweta, ONB-043
   Balram, ONB-059 Nitish). One session for every joiner waiting for it, not one per joiner:
   - The host gets one request a day (`calendar_ask_group`) listing everyone still waiting.
   - `PUT .../session` for one joiner sets the same time for everyone the host was asked about who
     has no time yet (or, when changing it, everyone booked at the old time and not yet invited).
     The answer lists them in `shared_with`.
   - One meeting: event id `ob<code>s<start>`; the invite row carries the whole group as
     attendees and is keyed by that list, so ten joiners make one Calendar write. Google sends each
     joiner their own invite.
   - A joiner who comes later joins the next booked session on or after their joining date (the
     meeting is updated with them added), without a new request to the host.
   - ONB-059 has a known time (the 28th, 16:00): everyone due that day is in one meeting.
   - Whether Shweta's and Balram's sessions are group sessions is assumed; HR to confirm.
6. **Group welcome post** (decided 2026-12-16). ONB-013's `draft` and ONB-025's `chat_post` are
   `shared`:
   - One joiner on a day: their own draft (`ONB-013`), approval and post, as before.
   - Two or more joining the same day: **one** draft (`ONB-013.group`, one line per joiner:
     name, role, team, manager), **one** approval for all of them (`draft.group` lists their
     task instances; approve or reject applies to all), and **one** post on the joining day
     (key `grp|ONB-025|a0|post|approval<id>`).
   - A joiner whose details are not filled in yet (ONB-005 open) is left out and gets their own
     draft later.
   - After the post, Pratishtha is told once (`notify`, `ONB-025.notify`) to add the photo as a
     reply: one group photo for a group. The agent does not post photos itself.
7. Writes (`clients/workspace.py`) are all safe to repeat: Calendar events have our own id (409 →
   update), Chat memberships 409 = already in, Sheets rows are matched by email / emp code and
   updated or appended (columns found by header text), Drive copies only if the name is not in the
   folder, Directory updates return the user id, kept as the joiner's Chat id.

**I. Reports (`reports/build.py`, tracker sheet "Agent Reports & Rules"):**

| Report | To | When | Says |
|---|---|---|---|
| RPT-02 daily | Pratishtha | 09:30, working days | Steps due today, late steps (worst first, with the owner's name), approvals waiting or on hold, joiners starting in the next 7 days |
| RPT-03 readiness | Pratishtha, Shweta | 17:00 on the last working day before a joining date | Per joiner, GREEN / RED for each `readiness_item` task: laptop sent, email + forms + documents, laptop agreement, training plan |
| RPT-04 weekly | Shweta | 10:00 on the first working day of the week | Joiners in progress (% done, late count), late steps by person, open background checks and where they stand |
| RPT-05 monthly | Shweta, Niranjan, Vidit | First working day of the month, about last month | Steps due last month done on time (target 95%), the steps most often late, who started, survey answers (happy / unhappy) |

A `job_runs` row `report|<kind>|<period>` makes it once-only; it goes through the outbox (Chat or
email, shadow mode). The text is fixed for now; the agent's `summarizer` will write it later.
RPT-01 (the live tracker) is the dashboard.

**G. HRMS:** ONB-052 (HRMS account), ONB-054 (goals / Balanced Scorecard) and ONB-062 (probation)
call new HRMS routes `/internal/onboarding/*` with their own key from Secret Manager. Employee
creation **reuses the HR agent's existing endpoints**; nothing is duplicated.
Built as an `hrms` action (`op`: `create_employee`, `open_goals`, `open_probation_review`) that
queues an outbox row on the `hrms` channel, so shadow mode, retries and the audit apply as to any
write. Until `HRMS_BASE_URL` is set the action waits ("missing HRMS_BASE_URL") and the owner gets
the usual reminders. ONB-052 is done once the account is queued; ONB-054 and 062 stay open until
HR marks them. The routes, body and key header in `clients/hrms.py` are an **assumed contract**,
to be replaced by the existing-agents team's answer (OA-12); a 409 counts as done and a call that
may have gone through is never resent.

---

## 3. Data model (Cloud SQL, PostgreSQL)

```
people          id, name, email, phone, chat_user_id, roles[]
joiners         id, name, emp_code, offer_accepted_on, doj, work_mode,
                is_vts, is_fresher, is_senior (nullable), is_finance_hr,
                manager_id, mentor_id, domain_owner_id, recruiter_id,
                hr_buddy_id, work_buddy_id, laptop_type, seat, delivery_address,
                birth_date, chat_user_id UNIQUE, pilot (bool), status,
                tracked_from (date, nullable: the day the agent took the joiner on)
task_instances  id, joiner_id, task_code, catalog_version, applicable, due_on,
                status, completed_at, completed_by, approval_status,
                outcome, outcome_at, session_at, data JSONB (e.g. the report id)
                UNIQUE (joiner_id, task_code)
approvals       id, task_instance_id, approver_id, kind, draft JSONB, card_message_id,
                decision, decided_by, decided_at
outbox          id, idempotency_key UNIQUE, joiner_id, task_instance_id, channel,
                recipient, payload JSONB, send_after, status, attempts, last_error,
                cloud_task_name, sent_at, audience, exempt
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
| Chat | adding joiners to spaces only. Messages and cards go as the HR Assistant app (`CHAT_APP_SA`, see Sending below) |
| Drive | photo folder, background-check report, documents |
| Admin Directory | job title, manager, team (ONB-027) |
| **Sheets (to confirm)** | Resource Management, anniversary, birthday and order sheets (ONB-014, 027, 036). Not in the review's list; Drive scope alone may not be enough for cell updates. |

**Dashboard sign-in (`security/dashboard.py`).** The dashboard is its own Cloud Run service,
`onboarding-dashboard`, from the orchestrator's image, behind Identity-Aware Proxy
(`DASHBOARD_AUTH=iap`; who may sign in: `DASHBOARD_ACCESS` in `deploy.env`). The orchestrator
service itself is not behind IAP: Scheduler, Cloud Tasks and Pub/Sub call it with OIDC tokens
whose audience is its URL, and IAP does not accept those, so on it the dashboard pages refuse
every request (no IAP header). IAP signs the user in with Google and adds `X-Goog-IAP-JWT-Assertion`;
the service checks it again (issuer IAP, audience `IAP_AUDIENCE`), so a request that bypasses IAP
is refused. "IAP, staff" in the route table means:

| Who | Can |
|---|---|
| Not signed in, bad token, or not on the staff list | nothing (401 / 403) |
| Anyone in `people` (by email) | read every page and API; decide an approval when they hold its approver role, as on the Chat card |
| HR: `people.roles` has `pratishtha`, `shweta` or `hr_team`, or the email is in `DASHBOARD_ADMINS` | also add and change joiners, people, task status, answers, session times, background-check results |

Every change is audited as `dash:<email>`. `DASHBOARD_ADMINS` lets HR in before `people` is filled.
`/healthz` is open; `/jobs/*`, `/tasks/*`, `/chat/actions` and `/chat/peer` keep their OIDC checks.
`ALLOW_UNAUTHENTICATED_DEV` (local only) lets requests without the header in as an HR "dev" user
(`DEV_USER_EMAIL`). `DASHBOARD_AUTH=oauth` (a sign-in page of our own) is not built and refuses
everything.

**Sending (`orchestrator/clients/`, used when `USE_STUB_CLIENTS=false`).** No key files: every
credential comes from the Cloud Run service account.

| Channel | How | Needs |
|---|---|---|
| Gmail (`gmail.py`) | Delegation through `WORKSPACE_SERVICE_ACCOUNT_EMAIL`, acting as `WORKSPACE_IMPERSONATE_USER`; the JWT is signed by the IAM API | runtime SA: Token Creator on the delegation SA; Admin console: its client id allowed `gmail.send` |
| Chat (`chat.py`) | Impersonate `CHAT_APP_SA` with `chat.bot` only (as the HR agent does) and post in the app's DM with `people.chat_user_id` | runtime SA: Token Creator on `CHAT_APP_SA`; each staff member has added the HR Assistant app |
| Cloud Tasks (`cloud_tasks.py`) | Runtime SA; each task carries an OIDC token for `INVOKER_SERVICE_ACCOUNT` | runtime SA: `cloudtasks.enqueuer`, Service Account User on the invoker |

Errors: 429 and 5xx are retried by Cloud Tasks; other 4xx (bad address, app not added) fail the
row at once. A Chat message has a client id derived from its outbox key, so a repeat is answered
409 and counted as sent. A Gmail call that may have gone through (read timeout) is `failed`, never resent.
Chat cards with buttons come with approvals.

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

In order: enable the APIs; check the DB password secret exists; build both images with Cloud
Build (`deploy/cloudbuild.yaml`, tagged with the git commit); create the Cloud Tasks queue; run
`alembic upgrade head` as the Cloud Run job `onboarding-migrate`; deploy the agent (private, only
the runtime SA may invoke it) and the orchestrator (Cloud SQL over its socket, `DB_PASSWORD` from
Secret Manager, only the invoker SA may call it); the Pub/Sub push subscription to `/events`; and
the six Scheduler jobs from `schedule` in `config/rules.yaml`. Every step creates what is
missing and updates what exists, so it is safe to run again. `DRY_RUN=1 ./deploy.sh` prints every
change and makes none. Cloud Run URLs are worked out before the first deploy
(`https://<service>-<project number>.<region>.run.app`). Before the first deploy, `deploy/setup-iam.sh`
(once, by a project IAM admin) creates the service accounts and grants their roles; what it cannot
do (domain-wide delegation in the Admin console, roles on service accounts of other projects) it
prints with the exact values. `deploy/setup-db.sh` (once) creates the Cloud SQL instance, database, user and its password secret. Staging step by step: `docs/STAGING.md`.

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
│   ├── messages.yaml                 # action texts and HR's links (handbook, forms ...)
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
│   │   ├── reports/                  # build (RPT-02..05), send once per period, routes
│   │   └── db/
│   └── tests/
└── agent/                            # service 2
    ├── pyproject.toml
    ├── Dockerfile
    ├── src/onboarding_agent/
    │   ├── main.py                   # /invoke, caller check, settings
    │   ├── agents.py                 # drafter, reply, summarizer: instructions and checks
    │   ├── model.py                  # ADK LlmAgent on Vertex; FakeModel for tests
    │   ├── schemas.py                # input / output of each agent, length caps
    │   └── scope.py                  # scope floor, fixed texts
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

## 7. Task count: 62, not 67

The onboarding PDF says 67 steps and its summary adds up to 67 (29 + 10 + 26 + 2), but its stage
tables list only **62** steps by name. The tables also disagree with the summary by kind of help
(Agent does it 31 not 29, Prepares/approves 9 not 10, Person does/agent reminds 20 not 26).
HR said on 2026-12-15 to skip the 5 unnamed steps, so `tasks.yaml` has the 62 named steps only.
A step added later goes into `tasks.yaml` with no code change.

---

## 8. To confirm with the team that owns the existing agents
- The 1:1 router's forwarding contract for `app=onboarding` (payload shape and auth).
- `PEER_MESSAGE_URLS` format and the route name we should expose.
- The exact scope-floor fixed texts and length caps used today.
- The HR agent's employee-create endpoints and how `/internal/*` keys are issued.
- Whether the shared service account already has the Sheets scope.
