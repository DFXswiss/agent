# Design acceptance of work package WM-06: the shared parts of work management

The pictures of rule 8 of [work-management-work-packages.md](../../work-management-work-packages.md) for work package
WM-06 ([ADR-906](../../adr/906-work-management.md) section 10, "Lozenges, icons, avatars" and "Drag and drop shows
nothing the hub has not answered"; the specification is [06-web.md section 12.3a](../../spec/06-web.md#123a-visual-design-dfx-work),
"The shared parts of work management"). A record of its time: the pictures show the web client as pull request #1078
built it and are not kept up to date afterwards.

**How they were made.** By `web/e2e/work-parts.spec.ts` with `DESIGN_ACCEPTANCE=<this directory>`, with Playwright
(Chromium) in a work VM against the hub test server of the end-to-end suite (a real hub with a real PostgreSQL, work
management switched on) and the data its tests create through the hub's routes (`web/e2e/helpers/work.ts`): the topic
"Payments" with the key prefix PAY and its keys started, the workflow "Review flow" with the own status "In review"
and a move to "completed" that needs a person, the own type "Research spike", an epic with a story and two sub-tasks, a
bug and a task without a topic. The device's colour scheme was set to light or dark. Desktop: 1280 × 720 CSS px.
Phone: the suite's profile Pixel 7. Each picture is the viewport with the named part in it.

**File names.** `<number>-<screen>-<light|dark>-<desktop|phone>.png`.

| Pictures | Screen | What it shows (ADR-906 section 10) |
|---|---|---|
| `01-task-list-ticket-parts` | the full task list | the key before the title, the handle `#7` where the topic has no keys; type icons in the platform's own pairing (layers, open book, circle with a dot, warning triangle, corner arrow, an own type's icon in its colour); the priority signal of one to four bars, the fourth level red; the lozenge in the colour of the status category, the own status "In review" by its name; the avatar; the epic badge in the epic's colour; the children's progress from the hub's per-reader object |
| `02a-task-page-heading-with-key` | a task page | the key before the title in the heading |
| `02b-task-page-key-link-in-description` | the tab "Details" | a key in the sealed description is a link that opens its task; the text stays as written |
| `03-status-groups` | the task list grouped by status | the handle of each row and "Move to …" |
| `04-move-by-keyboard-over-a-target` | the same, a row lifted by keyboard | every status is a target; the target under the item is outlined; the handle shows it is lifted |
| `05-move-pending` | the same, after the drop | the row at its drop place with "Waiting for confirmation"; the counts are still the hub's |
| `06-move-refused` | the same, after the hub's refusal | the row back at its old place with the refusal in words ("it first needs a person") and "Dismiss" |
| `07-move-menu` | the menu "Move to …" | the same move without a drag, for every device and person |
| `08-move-by-pointer` (desktop only) | a row dragged with the mouse | the item follows the pointer, the target is outlined |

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
