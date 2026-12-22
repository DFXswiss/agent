# Design acceptance of work package WM-11a: the query field and the saved filters

The pictures of rule 8 of [work-management-work-packages.md](../../work-management-work-packages.md) for work package
WM-11a ([ADR-906](../../adr/906-work-management.md) section 10, "Navigation and visual design", "Tokens, light and
dark", "Phone", "Accessibility"; section 6; the specification is the task overview of
[06-web.md section 5.1a](../../spec/06-web.md)).
A record of its time: the pictures show the web client as pull request #1991 built it and are not kept up to date
afterwards.

**How they were made.**
By `web/e2e/query.spec.ts` with `DESIGN_ACCEPTANCE=<this directory>`, with Playwright (Chromium) in a work VM against
the hub test server of the end-to-end suite (a real hub with a real PostgreSQL, work management switched on) and the
data its tests create through the hub's routes (`web/e2e/helpers/work.ts`, `seedWork`): the topic "Payments" with the
key prefix PAY, the workflow "Review flow", an epic with a story and two sub-tasks, a bug, a task of an own type and a
task without a topic.
The device's colour scheme was set to light or dark.
Desktop: 1280 × 720 CSS px; phone: the suite's profile Pixel 7.
Each picture is the viewport with the named part in its middle.
Every picture's page passed the suite's checks first: no axe violation in both themes, no layout problem, no sideways
scroll.

**File names**: `<number>-<screen>-<light|dark>-<desktop|phone>.png`.

**The pictures and what each shows (ADR-906 section 10 unless named otherwise).**

- `01-completion` - the query field while typing `topic = Pay`: the completion offers the topic "Payments" of the
  organization's sealed profiles as a button with a name, in a popover below the form that moves nothing on the page
  and is shown only while the field has the focus ("Layout and flow are those a Jira user knows"; "every icon control
  has a name"; ADR-796 C3 and C8 of the page at rest); on the phone the field has a row of its own above its buttons ("Every page works down to a
  phone ... no page scrolls sideways"; section 6, "Query language").
- `02-refusal` - the text `status = tod` applied by Enter, the focus still in the field: refused in words with the field
  it concerns, announced as an alert, the field marked invalid, the options closed so nothing covers the refusal, and no
  "Save query as filter" ("moves and refusals are announced"; section 6, saved filters).
- `03-save-form` - the form "Save query as filter" for the applied query `topic = Payments AND urgency = high`: the
  name and "Share with the organization" ("Spacing, typography and density are those of the existing design system";
  section 6, saved filters).
- `04-applied` - the saved filter applied: "Applied: Urgent payments (shared)", pressed in the shared `Picker`, with
  "Rename", "Make private" and "Delete" ("the existing design system").
- `05-delete-confirm` - the confirmation before deleting, a named alert dialog that says every version stays stored
  ("Accessibility"; "contrast holds in both themes").
