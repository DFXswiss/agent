# Design acceptance of work package WM-06: the shared parts of work management

The pictures of rule 8 of [work-management-work-packages.md](../../work-management-work-packages.md) for work package
WM-06 ([ADR-906](../../adr/906-work-management.md) section 10, "Lozenges, icons, avatars" and "Drag and drop shows
nothing the hub has not answered"; the specification is [06-web.md section 12.3a](../../spec/06-web.md#123a-visual-design-dfx-work),
"The shared parts of work management").
A record of its time: the pictures show the web client as pull request #1078
built it and are not kept up to date afterwards.

**How they were made.**
By `web/e2e/work-parts.spec.ts` with `DESIGN_ACCEPTANCE=<this directory>`, with Playwright
(Chromium) in a work VM against the hub test server of the end-to-end suite (a real hub with a real PostgreSQL, work
management switched on) and the data its tests create through the hub's routes (`web/e2e/helpers/work.ts`): the topic
"Payments" with the key prefix PAY and its keys started, the workflow "Review flow" with the own status "In review"
and a move to "completed" that needs a person, the own type "Research spike", an epic with a story and two sub-tasks, a
bug and a task without a topic.
The device's colour scheme was set to light or dark.
Desktop: 1280 × 720 CSS px.
Phone: the suite's profile Pixel 7.
Each picture is the viewport with the named part in it.

**File names.**
`<number>-<screen>-<light|dark>-<desktop|phone>.png`.

**The pictures and what each shows (ADR-906 section 10).**

- `01-task-list-ticket-parts`
  - Screen: the full task list
  - Shows: the key before the title, the handle `#7` where the topic has no keys
  - Shows: type icons in the platform's own pairing (layers, open book, circle with a dot, warning triangle, corner
    arrow, an own type's icon in its colour)
  - Shows: the priority signal of one to four bars, the fourth level red
  - Shows: the lozenge in the colour of the status category, the own status "In review" by its name
  - Shows: the avatar and the epic badge in the epic's colour
  - Shows: the children's progress from the hub's per-reader object, the bar filled only with the completed share
    ("0 of 1 children completed" is an empty bar, never a full one)
- `02a-task-page-heading-with-key`
  - Screen: a task page
  - Shows: the key before the title in the heading
- `02b-task-page-key-link-in-description`
  - Screen: the tab "Details"
  - Shows: a key in the sealed description is a link that opens its task; the text stays as written
  - Shows: a key of the topic that names no task is a link as well (it says so when pressed); the key inside the
    address `https://logs.example/?id=PAY-2` is no link
- `03-status-groups`
  - Screen: the task list grouped by status
  - Shows: the handle of each row and "Move to …"
- `04-move-by-keyboard-over-a-target`
  - Screen: the same, a row lifted by keyboard
  - Shows: every status is a target; the target under the item is outlined; the handle shows it is lifted
- `05-move-pending`
  - Screen: the same, after the drop
  - Shows: the row at its drop place with "Waiting for confirmation"; the counts are still the hub's
  - Shows: its handle has the keyboard focus there; its controls are dimmed while they wait
- `06-move-refused`
  - Screen: the same, after the hub's refusal
  - Shows: the row back at its old place with the refusal in words ("it first needs a person") and "Dismiss"
  - Shows: the focus is on its handle again
- `07-move-menu`
  - Screen: the menu "Move to …"
  - Shows: the same move without a drag, for every device and person
- `08-move-by-pointer` (desktop only)
  - Screen: a row dragged with the mouse
  - Shows: the item follows the pointer, the target is outlined
- `09-move-into-a-collapsed-group`
  - Screen: the task list grouped by status, "Begun" collapsed, a row moved there by keyboard
  - Shows: below the collapsed header the waiting row with "Waiting for confirmation"; the header has the keyboard
    focus and names the waiting row (the row's own handle is hidden in the collapsed group)

## A move into a collapsed group

| | Light | Dark |
|---|---|---|
| Desktop | ![Collapsed, light, desktop](09-move-into-a-collapsed-group-light-desktop.png) | ![Collapsed, dark, desktop](09-move-into-a-collapsed-group-dark-desktop.png) |
| Phone | ![Collapsed, light, phone](09-move-into-a-collapsed-group-light-phone.png) | ![Collapsed, dark, phone](09-move-into-a-collapsed-group-dark-phone.png) |

## The ticket parts of a row

| | Light | Dark |
|---|---|---|
| Desktop | ![Rows, light, desktop](01-task-list-ticket-parts-light-desktop.png) | ![Rows, dark, desktop](01-task-list-ticket-parts-dark-desktop.png) |
| Phone | ![Rows, light, phone](01-task-list-ticket-parts-light-phone.png) | ![Rows, dark, phone](01-task-list-ticket-parts-dark-phone.png) |

## A move the hub refused

| | Light | Dark |
|---|---|---|
| Desktop | ![Refused, light, desktop](06-move-refused-light-desktop.png) | ![Refused, dark, desktop](06-move-refused-dark-desktop.png) |
| Phone | ![Refused, light, phone](06-move-refused-light-phone.png) | ![Refused, dark, phone](06-move-refused-dark-phone.png) |
