# Design acceptance of work package WM-20: the status board of a topic and its sub-pages

The pictures of rule 8 of [work-management-work-packages.md](../../work-management-work-packages.md) for work package
WM-20 ([ADR-906](../../adr/906-work-management.md) section 3, "Rank, the status board, swimlanes, WIP limits and board
configuration", and section 10, "Navigation and visual design"; the specification is
[06-web.md section 12.1h](../../spec/06-web.md)).
A record of its time: the pictures show the web client as pull request #2541 built it and are not kept up to date
afterwards.

**How they were made.**
In a work VM against the hub test server of the end-to-end suite (`scripts/hub_test_server.py`: a real hub with a real
PostgreSQL 16 serving the web client built by `web/scripts/build.mjs`, every feature on, its community keeper and
device double), with the data `seedBoard` creates through the hub's routes (`web/e2e/helpers/work.ts`): the topic
`Payments` with the stored board "Delivery" - "To do" with twelve tasks, "In progress" with a WIP limit of one and two
tasks, "Done" -, its quick filters "Urgent work" and "Title has rot" (pinned) and "Bugs" (behind "More filters"), and the
board "By epic" with the epic as its swimlane.
The steps and states are those of `web/e2e/board.spec.ts`, run by a plain Playwright script with the suite's helpers
(`onboard`, `PageUser`, `seedBoard`), because the platform runs no Playwright test runner in a work VM (ADR-1594) and a
test VM brings no file back; the script checks each state before its picture.
Every picture's page passed the suite's checks first: no axe violation in both themes, no layout problem (touch targets
on a phone), no sideways scroll; the board and both sub-pages also passed the calm-page check (C2, C3, C7, C8, C9, C12).
The device's colour scheme was set to light or dark.
Desktop: 1280 × 720 CSS px (the suite's profile Desktop Chrome); phone: the suite's profile Pixel 7.

**File names**: `<number>-<screen>-<light|dark>-<desktop|phone>.png`.

**The pictures and what each shows (ADR-906 section 10 unless named otherwise).**

- `01-board` - the view "Board" of the topic, chosen in the sidebar's tree of the topic on the desktop and in the topic's
  page bar on a phone ("Sidebar": a topic's views): the board's name from its sealed profile, the choice of the board,
  the pinned quick filters and "More filters (1)", the hub's figures, and the columns with the hub's counts, the first
  cards of a column by rank, each with its key and title as the link, its ticket parts, its handle, its arrows and
  "Move to …" (section 3: "the board the hub computes"; "Calm pages without an allow-list entry": at most ten cards,
  C2); from `md` the columns side by side, on a phone one column with the column switch ("Phone": no page scrolls
  sideways).
- `02-board-wip` - the column "In progress" over its WIP limit: "Over its limit of 1" in the colour of a danger, never
  the hub's count of every task (section 3: "WIP limits warn, they do not refuse"; "Tokens, light and dark").
- `03-board-filter-refused` - "Urgent work" applied and "Title has rot", whose query has a part only the browser could
  evaluate, switched on as well: the notice says the filters are not applied, the switch stays pressed, dashed, and
  the counts are the hub's without the filters (section 3: the quick filters "applied by WM-20"; section 6).
- `04-column-all` - the full list of "To do" on its sub-page, with the same notice of the address's filters, the
  search, the number of entries, the order and "Back to the board" ("One place per view"; C3, C4).
- `05-move-pending` - a card moved by keyboard to "In progress": at its drop place with "Waiting for confirmation",
  the counts unchanged until the hub answers, the focus on its handle; on a phone the column switch follows the card
  ("Drag and drop shows nothing the hub has not answered"; "Accessibility").
- `06-move-refused` - the bug moved to "Done" without a person: the hub refused it, the card stands at its old place
  with the refusal in words and "Dismiss" ("Drag and drop shows nothing the hub has not answered").
- `07-board-lanes` - the board "By epic": the heads of its columns and its lanes, each closed, named by the epic's key
  and title or "No epic", with "1 card" or "{n} cards" (section 3: "Swimlanes ... the hub answers the lanes"; C6).
- `08-lane-open` - the lane of the epic opened on request, with its own columns and cards (section 3; C6).
- `09-lanes-all` - the list of the lanes on its sub-page, opened directly by its address: every name read, each leading
  to its lane on the board ("One place per view"; C4).
