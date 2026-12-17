# Design acceptance of work package WM-08: the task page in two columns

The pictures of rule 8 of [work-management-work-packages.md](../../work-management-work-packages.md) for work package
WM-08 ([ADR-906](../../adr/906-work-management.md) section 10, "The task page", "Lozenges, icons, avatars",
"Accessibility"; sections 1 and 2; the specification is
[06-web.md section 5.2e](../../spec/06-web.md#52e-the-tab-details-in-two-columns-work-management-wm-08-adr-906-1-2-10)).
A record of its time: the pictures show the web client as pull request #1395 built it and are not kept up to date
afterwards.

**How they were made.**
By `web/e2e/task-page.spec.ts` with `DESIGN_ACCEPTANCE=<this directory>`, with Playwright (Chromium) in a work VM
against the hub test server of the end-to-end suite (a real hub with a real PostgreSQL, work management switched on) and
the data its tests create through the hub's routes (`web/e2e/helpers/work.ts`, `seedTaskPage`): the topic "Payments"
with the key prefix PAY, the workflow "Review flow" with the own statuses "In review" and "Shipped", a move into
"completed" that needs a person and every child completed, the transition "Ship it" that needs a resolution, the
resolution "Won't do", an epic with a story and two sub-tasks, a bug.
The device's colour scheme was set to light or dark.
Desktop: 1280 × 720 CSS px; phone: the suite's profile Pixel 7.
Each picture is the viewport with the named part in it.

**File names**: `<number>-<screen>-<light|dark>-<desktop|phone>.png`.

**The pictures and what each shows (ADR-906 section 10 unless named otherwise).**

- `01-two-columns` - the tab "Details" of the story: the content on the left, the status with the agent's state and the
  detail column on the right ("The task page ... two columns on a wide screen"); on the phone one column, the status
  first ("On a phone the columns stack").
- `02-detail-column` - the detail column: person with avatar, creator, type with its icon, urgency with the priority
  icon, parent as the key before the title, the epic badge in the epic's colour, the key with the copy control, topic,
  GitHub ("the detail column on the right"; section 2, "Keys everywhere").
- `03-children` - the children by rank with the shared parts and the progress of the hub's per-reader object (section 2,
  "Children, progress and the epic"; "Lozenges, icons, avatars").
- `04-status-menu` - the status button's menu: only the moves the hub answers, a default status by its category, the
  own transition "Ship it" by its name, the move that still needs every child completed shown and not choosable
  (section 1, "The hub enforces"; "the status button with the transitions the hub answers").
- `05-status-pending` - a move on its way: the lozenge keeps the status the hub holds, the pending mark ("shows nothing
  the hub has not answered").
- `06-status-refused` - the hub's refusal said in words beside the button with "Dismiss" ("moves and refusals are
  announced").
- `07-resolution-asked` - a move that needs a resolution asks for one of the organization's resolutions (section 1,
  "Resolutions").
- `08-type-menu` - the type field's menu of the types the topic offers, each with its icon (section 2, "Types").
- `09-parent-picker` - the parent picker found by a key typed in lower case: only tasks one level above in the task's
  workgroup (section 2, "Hierarchy in three levels").
- `10-epic-colour` - an epic's colour: the closed list of label colours, each named in words, the chosen one pressed
  (section 2, "An epic has a colour").
- `11-children-moved` - a child moved up by anchor, the focus on its control at its new place ("Every drag has a
  keyboard equivalent; focus is visible").
- `12-children-full-list` - the full list of twelve children on its sub-page ("Calm pages without an allow-list
  entry", D-906-5).
- `13-link-by-key` - the link form takes a key and offers the task it names (section 2, "Keys everywhere").
- `14-two-columns-de`, `15-status-menu-de` - the page and the status menu in German (where the texts differ).
- `16-children-full-list-searched` - the full list of an epic's 205 children (`/o/:org/t/:task/children`), read in pages of
  200 by the list's cursor, searched by a title typed by keyboard: one entry of 205, as a member sees it ("Calm pages
  without an allow-list entry", D-906-5; section 2, "Children, progress and the epic").
- `17-children-full-list-by-status` - the same list in the order of the status the member chose instead of the rank,
  from its start.
