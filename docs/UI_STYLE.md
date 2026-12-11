# UI style: match the BigStep HRMS

The onboarding web pages should feel like part of the BigStep HRMS (hrms.bigsteptech.com) that HR already uses. These notes come from the HRMS pages Mode of Working, My Attendance, WFH Credit, My WFH Requests and My Claims (December 2026).

All of it is implemented in `orchestrator/src/onboarding_orchestrator/ui.py`. Build new pages with `layout()`, `stat_card()`, `badge()` and `rule()` rather than writing new CSS.

## Layout
- **Left sidebar, 280 px**, full height.
  - Top: the wordmark and a small uppercase product tag (HRMS shows "HRMS"; we show "ONBOARDING").
  - Middle: uppercase group labels with nav items under them.
  - Bottom: the Light/Dark Mode switch and the signed-in user.
- **Active nav item:** blue text on a soft blue tint, with rounded corners.
- **Main area:**
  - A page title (32 px, bold) with an optional subtitle.
  - The main action sits on the right of the title row: a filled blue button, or a pill-shaped outline button.
  - The title row can sit on a slightly lighter band with a bottom border, as on Mode of Working.

## Colour (dark theme is the default)
| Token | Dark | Used for |
|---|---|---|
| `--bg` | `#0b1120` | page background |
| `--side` | `#161e2e` | sidebar |
| `--card` | `#1a2334` | cards, tables |
| `--line` | `#273246` | borders, row dividers |
| `--text` / `--muted` | `#f1f5f9` / `#8b96a8` | text |
| `--blue` / `--blue-hi` | `#2563eb` / `#3b82f6` | buttons, links, active state |
| hero card | gradient `#2f7cf6` → `#1d5fd6` | the one key fact on a page |

A light theme with the same token names is switched from the sidebar and remembered by the browser.

## Type
- **Font:** DM Sans, with system-ui as the fallback.
- **Section labels:** 12 px, uppercase, wide letter-spacing, muted. They are often followed by a thin line running to the right edge ("HELP & RESOURCES ———").
- **Numbers in stat cards:** large and bold.

## Components
- **Cards:** 16 px radius, 1 px border, about 24 px padding.
  - At most one blue gradient "hero" card per page. It has an uppercase label, a big value, and a short white dash under it.
- **Tables:** inside a rounded card.
  - Header row: muted, sentence case, no heavy rule.
  - Rows: about 16 px padding, thin dividers.
  - Rows that don't count (weekends in HRMS; tasks that don't apply here) get a slightly lighter background.
  - Dates are shown as "Mon, **7 Dec 2026**".
- **Status badges:** small rounded rectangles with tinted backgrounds. A dot shows a state.
  - green: done or present
  - amber: due or waiting
  - red: overdue or a problem
  - blue/cyan: in progress or for information
  - grey: not applicable or off
- **Tabs:** text tabs with a coloured underline under the active one, and an optional round count chip ("Pending 0").
- **Empty state:** centred muted sentence inside the card ("No claims here").
- **Form fields:** dark inputs with a 1 px border and 8 px radius. The label sits above in small muted text.

## Rules
- Don't copy HRMS assets such as the logo or icons. Use the text wordmark and simple line icons.
- Keep every page usable at 900 px wide: below that width the sidebar folds into a top bar.
