# Questions for other teams (drafts, not sent)

Two messages, ready to copy. Each question says what the code assumes today, so the answer
can be a short "yes" or a correction. Tickets: OA-6, OA-8, OA-11, OA-12, OA-13, OA-14 in
`docs/vector-oa-tickets.md`.

---

## Message 1: to the team that owns the existing Gemini agents (1:1 Connect, gifting, HR agent)

**Subject:** Onboarding agent: 6 things to confirm so it plugs into the HR Assistant app

Hi team,

We're building the onboarding agent to match your setup: two Cloud Run services (orchestrator
on FastAPI, agent on ADK + `gemini-3.5-flash-lite`), the shared "BigStep - HR Assistant" Chat
app, one domain-wide-delegation service account, and default-off flags with a pilot allowlist.
The code is done and tested with stubbed Google clients. Before we deploy to staging, we need
you to confirm 6 points. For each one, here's what we assumed. A yes, or a correction, is enough.

**1. Router forwarding for `app=onboarding`**
- We assumed the 1:1 router forwards card clicks with `app=onboarding` to
  `POST {orchestrator}/chat/actions`.
- The body is the raw Chat add-on click event, the same as the HR agent gets.
- The call carries an OIDC token from the router's service account. We accept only that
  account (`CHAT_ROUTER_SERVICE_ACCOUNT`).
- Our response replaces the card.
- **Please confirm:** the payload shape, the token audience (the orchestrator URL?), and the
  router service account email.

**2. Action allowlist for `onboarding`**
Please add these function names to the router's allowlist (fail-closed, like `app=hr`):
`ob_approve`, `ob_hold`, `ob_reject`, `ob_yes`, `ob_no`, `ob_match`, `ob_mismatch`, `ob_done`, `ob_edit`.
- **Please confirm:** the names are added, or tell us the naming rule you want instead.

**3. @mentions through `PEER_MESSAGE_URLS`**
We've built `POST {orchestrator}/chat/peer` against this assumed contract:
- Auth: an OIDC token from the router's service account, the same as `/chat/actions`.
- Body: the raw Chat event, either the add-on shape (`chat.messagePayload.message`) or the
  Chat app shape (`message`), plus an optional `"app": "onboarding"`.
- Answer: always `200 {}`. We send the reply ourselves through the HR Assistant app, so the
  router posts nothing back.
- **Please confirm or correct:**
  - the `PEER_MESSAGE_URLS` entry format
  - the request body
  - the auth
  - whether the router expects the reply text in the response instead

**4. Scope floor: fixed texts and length caps**
Our agent uses `IN_SCOPE` / `OUT_OF_SCOPE` / `PROMPT_INJECTION` with these fixed replies:
- OUT_OF_SCOPE: "Thanks for your message. I can help with your onboarding at BigStep. For anything else, HR will get back to you."
- PROMPT_INJECTION: "Sorry, I can't help with that. I've passed your message to HR."

Our length caps:

| Field | Max length |
|---|---|
| Reply | 1000 characters |
| Draft subject | 200 |
| Draft body | 4000 |
| Joiner message in | 2000 |

- **Please confirm:** whether these should match your exact texts and caps. If yes, please send them.

**5. HRMS internal API**
We need HRMS for:
- the HRMS account (ONB-052)
- BSC goals: KRA, KPI and Balanced Scorecard (ONB-054)
- probation feedback and confirmation (ONB-062)

The plan:
- New `/internal/onboarding/*` routes, keyed from Secret Manager, the same pattern as
  `/internal/one-on-one/*` and `/internal/hr-agent/*`.
- Reuse the HR agent's employee-create endpoints rather than duplicating them.

We've built the client against this assumed contract; only one file changes once you answer:
- One `POST` per step, each with a JSON body and an `Idempotency-Key` header:
  - `/internal/onboarding/employees`
  - `/internal/onboarding/goals`
  - `/internal/onboarding/probation-reviews`
- The key goes in an `X-Internal-Key` header.
- A 409 means "already exists".

**Please share:**
- The HR agent's employee-create endpoint(s): path, request and response.
- The header the key goes in.
- How an `/internal/*` key is issued, and the Secret Manager naming you use.
- Who should add the `/internal/onboarding/*` routes on the HRMS side: your team, HRMS, or us
  as a PR.

**6. Shared service account scopes**
We plan to use the shared domain-wide-delegation service account with these scopes:
- `gmail.send`
- `calendar.events`
- `chat.memberships`, `chat.memberships.app`, `chat.spaces.create`
- `drive`
- `admin.directory.user`
- `spreadsheets`

We need `spreadsheets` to write the Resource Management, anniversary, birthday and order
sheets (ONB-014, ONB-027, ONB-036).

**Please confirm:**
- Does the shared service account already have the Sheets scope? If not, can it be added?
- Should onboarding use the same service account, or its own?

Thanks! Happy to walk through the code or the architecture doc (`docs/ARCHITECTURE.md`) on a call.

---

## Message 2: to HR (Pratishtha, cc Shweta): **answered 2026-12-15**

HR's answers, now in the code (branch `feat/hr-answers`):
1. Skip the 5 unnamed steps.
2. Day one: welcome 10:00, laptop check 10:30, checklist 3:00 PM.
3. Calendar invites don't count toward the 3-a-day cap.
4. "Twice as fast" is about the pre-joining checklist items.
Still to come from HR: the staff email addresses (`docs/STAGING-VALUES.md`, section 5).

The message as it was sent:

**Subject:** Onboarding agent: a few decisions we need from HR

Hi Pratishtha,

The onboarding agent is almost ready for a trial run. There are 4 points in the onboarding
document only HR can settle. For each one we've written what the agent does until you decide.

**1. The 5 unnamed steps.** The document says there are 67 steps
(29 + 10 + 26 + 2), but its stage tables name only 62. Could you either name the other 5, or
confirm the count of 67 is wrong? Until then they are placeholders and the agent does nothing
for them.
One possible explanation, from comparing the summary with the tables: some rows may count as
two steps (for example "Offer letter and NDA", or "HR One account and session"), and a few
steps listed as "Agent does it" may really be "a person does it, the agent reminds" (the Vidit,
Shweta and Balram sessions, and the LinkedIn post).

**2. The 8:00 AM welcome message vs the 9:00 AM quiet hours.** The document says the welcome
goes out at 8:00 AM, but also says nothing is sent to a joiner between 8:00 PM and 9:00 AM.
- *Today:* the welcome waits until 9:00 AM.
- *Option:* we let fixed-time day-one messages (8:00 welcome, 9:30 laptop check, 4:00 PM
  checklist) skip quiet hours.

**3. Max 3 messages a day vs the first day.** On day one a joiner would get more than 10
messages: welcome, laptop check, buddy intro, G-Chat guide, PF/UAN email, 4 PM checklist, and
about 6 session invites.
- *Today:* the cap holds, so the rest wait until the next day.
- *Options:* calendar invites don't count, or day one goes as one "first-day schedule" message.

**4. "Everything moves twice as fast" in the last 3 days before joining.** What should this
mean, for example reminders every day instead of every 2 days?
- *Today:* switched off until you decide.

Thanks!

---

## Message 3: to HR (Pratishtha): laptop agreement reminders (ONB-009), not sent yet

**Subject:** Onboarding agent: when should laptop agreement reminders start?

Hi Pratishtha,

Thank you for the answers last time. They are all in the agent now.

One more question, about the laptop agreement that a new joiner signs before joining.

**What the document says:** "Before joining; every 2 days from DOJ until signed."
These two parts don't fit together. "Before joining" means it should be signed before the first
day, but "every 2 days from DOJ" means the reminders only start on the joining day.

**What happens today:** the joiner gets only one reminder, one day before joining. The "every 2
days" reminders would start after the joining day, which is too late to help.

**Example:** a joiner starts on Thursday 14 January.
- Today: one reminder on 13 January, the day before joining.
- Option A: reminders on 7, 9, 11 and 13 January.
- Option B: a reminder every 2 days from the day we request the laptop (a day after the offer is
  accepted), until the agreement is signed.

**Question:** when should the reminders start?
- **A)** 7 days before joining, then every 2 days until signed
- **B)** As soon as the laptop is requested, then every 2 days until signed
- **C)** Another day you prefer

In every option the reminders stop as soon as the joiner signs.

Thanks!

---

## Message 4: HR (group sessions)

**Subject:** Onboarding agent: are these sessions held for a group of joiners?

Hi Pratishtha,

When several people join together (for example 10 interns), the agent now treats some sessions
as **one session for the whole group**: the host gets one email asking for a time, enters it once,
and one calendar invite goes to everyone. Each joiner still gets their own invite and reminder.

We have set this up for:
- Company vision session with Vidit (the tracker says "next group session")
- Values and culture session with Shweta
- Data security session with Balram
- DevOps and Cloud session with Nitish (the 28th of each month)

**Questions:**
1. Are Shweta's and Balram's sessions also held for a group, or one joiner at a time?
2. If someone joins a few days after the group, should they join the group's session if it has
   not happened yet? (This is what the agent does now.)

Thanks!
