# Onboarding Agent: tickets for Vector (team OA)

Status as of 2026-12-15, checked against `main` (PR #16 merged) and branch `feat/hr-answers`. Split of work: everything
under **DevOps** belongs to the DevOps team; the rest is ours.

| Status | Tickets |
|---|---|
| Done | OA-1, OA-2, OA-5, OA-7, OA-9, OA-17, OA-19 |
| Code done, DevOps to apply | OA-3, OA-4 → OA-18 |
| Built on an assumed contract, to confirm | OA-6, OA-8 (on OA-12) |
| Done (HR answers, 2026-12-15) | OA-11, OA-20 |
| Questions drafted, not sent | OA-12, OA-13, OA-14 (`docs/questions-for-teams.md`) |
| Not started | OA-10 |
| Blocked by DevOps | OA-15, then OA-16 |

## Deploy and infrastructure

1. **Add Dockerfiles for both services** (P1, infra): **Done** (PR #8)
   `orchestrator/Dockerfile`, `agent/Dockerfile`, `docker-compose.yml`.

2. **Write deploy.sh** (P1, infra): **Done** (PR #8)
   Both Cloud Run services, the dashboard, migrations, Cloud Tasks queue, Pub/Sub push
   subscription and the six Scheduler jobs from `config/rules.yaml`; `DRY_RUN=1` prints every change.

3. **Set up IAP for the dashboard** (P1, infra): **Code done** (PR #10); applied by DevOps in OA-18
   `deploy.sh` puts the dashboard service behind IAP; the app checks the IAP token again.

4. **Grant service account roles and domain-wide delegation scopes** (P1, infra): **Script done** (PR #10); run by DevOps in OA-18
   `deploy/setup-iam.sh` creates the service accounts and roles and prints the Admin-console
   delegation entry (client id and scopes) for a Workspace super admin.

19. **Cloud SQL setup and staging settings** (P1, infra): **Done** (PR #14)
    `deploy/setup-db.sh` (instance, database, user; password straight into Secret Manager),
    `deploy.staging.env.example` (shadow mode), `docs/STAGING.md`. Also fixed `deploy/config.py`
    reading `KEY=   # comment` as the comment, which hid blank required settings.

## DevOps handoff

18. **Stand up staging** (P1, DevOps): **To hand over**
    Everything is in `docs/STAGING.md`. In order:
    1. A staging GCP project with billing.
    2. Fill in `deploy.staging.env` from `deploy.staging.env.example`.
    3. `DEPLOY_ENV=deploy.staging.env deploy/setup-db.sh`.
    4. `deploy/setup-iam.sh`, same `DEPLOY_ENV`.
    5. `./deploy.sh`, same `DEPLOY_ENV`. Each script has a dry run first (`DRY_RUN=1`).
    6. A Workspace super admin adds the delegation entry `setup-iam.sh` prints.
    7. Share with us: the three Cloud Run URLs, the dashboard sign-in working, and log access.

    Roles on the shared Workspace and Chat app service accounts live in another project; `setup-iam.sh`
    lists them for that project's owner. Gmail, Calendar and Chat stay off until OA-12 gives
    `WORKSPACE_SERVICE_ACCOUNT_EMAIL`, `CHAT_APP_SA` and the router settings.
    Done when: `/healthz` answers, HR can sign in to the dashboard, and a forced `onboarding-sweep` run shows in the logs.

## Features

5. **Joiner replies in Chat: POST /events (flow F)** (P1, feature): **Done** (PR #9)
   Pub/Sub push → reply agent → intent mapped to a task answer, or routed to HR; off-scope and
   injection messages get the fixed text.

6. **@mentions through the router: POST /chat/peer** (P2, feature): **Built on an assumed contract**; confirm with OA-12
   `messaging/peer.py`. The router's OIDC token; raw Chat event (add-on or Chat app shape);
   answered like `/events` (once only, reply through the outbox); always `200 {}`.

7. **Add config/rules.yaml** (P2, feature): **Done**
   Escalation, quiet hours, daily cap, reminder time and job schedules.

8. **HRMS client** (P2, feature): **Built on an assumed contract**; confirm with OA-12
   `clients/hrms.py` and an `hrms` action on ONB-052 (create the account), 054 (open the goal
   sheet) and 062 (open the probation review), through the outbox. Waits until `HRMS_BASE_URL`
   is set. Routes, body and key header to replace once the team answers.

9. **Sync joiners from the master sheet** (P3, feature): **Done**
   `POST /jobs/sync-joiners`, every hour on working hours (`schedule.sync_joiners`).

10. **Ongrid background-check integration** (P3, feature): **Not started**
    Replaces the manual `POST /api/joiners/{id}/background-check` for ONB-003. Needs Ongrid's
    API docs and who holds the account.

## Open questions

Drafted in `docs/questions-for-teams.md`; not sent yet.

11. **HR: name the 5 missing steps ONB-063..067** (P2, question): **Done** (HR answered 2026-12-15)
    HR: skip them. The placeholders are removed from `tasks.yaml`; the catalog has the 62 named steps.

12. **Confirm the contract with the existing-agents team** (P1, question): Message 1, points 1, 3, 4, 5
    Router forwarding for `app=onboarding`; `PEER_MESSAGE_URLS` format; scope-floor texts and
    caps; HR agent employee-create endpoints and `/internal/*` keys.

13. **Confirm Sheets scope for sheet updates** (P2, question): Message 1, point 6
    ONB-014, 027, 036 write to sheets; the Drive scope alone may not be enough.

14. **Router allowlist for card buttons** (P2, question): Message 1, point 2
    `ob_approve`, `ob_hold`, `ob_reject`, `ob_yes`, `ob_no`, `ob_match`, `ob_mismatch`, `ob_done`, `ob_edit`.

20. **HR decisions on messaging rules** (P2, question): **Done** (HR answered 2026-12-15), branch `feat/hr-answers`
    - Day-one times: welcome 10:00, laptop check 10:30, checklist 3:00 PM (were 8:00, 9:30, 4:00 PM).
      `fixed_time_exempt` is on, so the cap never pushes these to the next day.
    - Calendar invites don't count toward the 3-a-day cap. Reminders 60 minutes before a session
      skip the cap too, since a next-day reminder would come after the session (our call; check with HR).
    - "Twice as fast" = pre-joining checklist items (stages 1 and 2): in the last 3 working days
      before joining, their every-N-days reminders come twice as often. RULE-04 is on.
    - Decided by us on 2026-12-15: the "3 days" are working days; on the joining day the welcome
      always goes first; the laptop's "2 hours late" counts from the 10:30 check (alert at 12:30).
    - Still to confirm with HR: fixed-time steps and session reminders skip the cap, and when the
      laptop agreement reminders (ONB-009) should start (`docs/questions-for-teams.md`, Message 3).

## Rollout

15. **Shadow-mode run in staging** (P1, rollout): **Blocked by OA-18**
    `ONBOARDING_ENABLED` on, `ONBOARDING_SEND_ENABLED` off; check the logged messages for one
    test joiner against the tracker dates.

16. **Pilot with an allowlist** (P2, rollout): **Blocked by OA-15**
    Sending on for joiners in `ONBOARDING_PILOT_ALLOWLIST` only; HR signs off before everyone.

## Housekeeping

17. **Merge feat/dashboard-auth** (P2, chore): **Done** (PR #7)
    The pending `docs/architecture.html` change is still uncommitted locally: decide whether to keep it.
