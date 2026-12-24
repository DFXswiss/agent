# Design acceptance of work package WM-21: the backlog and the sprints of a topic

The pictures of rule 8 of [work-management-work-packages.md](../../work-management-work-packages.md) for work package
WM-21 ([ADR-906](../../adr/906-work-management.md) section 4, "Sprints, story points and the backlog", and section 10,
"Navigation and visual design"; the specification is [06-web.md section 12.1i](../../spec/06-web.md)).
A record of its time: the pictures show the web client as pull request #2578 built it and are not kept up to date
afterwards.

**How they were made.**
In a work VM against the hub test server of the end-to-end suite (`scripts/hub_test_server.py`: a real hub with a real
PostgreSQL 16 serving the web client built by `web/scripts/build.mjs`, every feature on, its community keeper and
device double), with the data `seedBacklog` creates through the hub's routes (`web/e2e/helpers/work.ts`): the topic
`Payments` with the stored Scrum board "Sprints" in story points, its active sprint "Checkout sprint" (goal "Ship the
new checkout", from the day of the run for two weeks) with the story and the bug, the planned sprint "Fraud checks" with
the research task, a third planned sprint without a name, and eleven tasks in the backlog proper.
The steps and states are those of `web/e2e/backlog.spec.ts`, run by a plain Playwright script with the suite's helpers
(`onboard`, `PageUser`, `seedBacklog`), because the platform runs no Playwright test runner in a work VM (ADR-1594) and a
test VM brings no file back; the script checks each state before its picture.
Every picture's page passed the suite's checks first: no axe violation in both themes, no layout problem (touch targets
on a phone), no sideways scroll; the backlog, both of its sub-pages and the board also passed the calm-page check (C2,
C3, C7, C8, C9, C12).
The backlog measured 1,349 px on the desktop (limit 1,385 at 1470 × 923) and 2,522 px on a phone (limit 2,532 at 390 × 844).
The pictures found two defects that were fixed before these were taken: the backlog was 2,131 px high with two lines per task and the first planned sprint open, and on a phone the menu "Move to …" of a task opened past the screen's right edge (it now keeps the right edge of its button, `align="end"` of `MoveMenu`).
The device's colour scheme was set to light or dark.
Desktop: 1280 × 720 CSS px (the suite's profile Desktop Chrome); phone: the suite's profile Pixel 7.

**File names**: `<number>-<screen>-<light|dark>-<desktop|phone>.png`.

**The pictures and what each shows (ADR-906 section 10 unless named otherwise).**

- `01-backlog` - the view "Backlog" of the topic, chosen in the sidebar's tree of the topic on the desktop and in the
  topic's page bar on a phone ("Sidebar": a topic's views): the active sprint open with its tasks, the planned ones
  closed, each with its name from the sealed profile (the sprint without a name named "Sprint 3"), state, days, the hub's
  count and estimate in story points and the acts of a planner in its heading line, the goal of the active sprint, and
  the backlog proper with its first ten tasks, one line each, and "Show all 11" (section 4: "the backlog the hub
  computes"; "Calm pages without an allow-list entry": C2, C6).
- `02-backlog-all` - the full list of the backlog proper on its sub-page, with the search, the number of entries, the
  order and "Back to the backlog" ("One place per view"; C3, C4).
- `03-plan-pending` - a task planned into "Fraud checks" by its menu "Move to …": at its drop place with "Waiting for
  confirmation" until the hub answers ("Drag and drop shows nothing the hub has not answered"; "Accessibility").
- `04-plan-refused` - a task planned into the active sprint that the hub refuses as full (a sprint holds at most 50
  tasks): the task stands at its old place in the backlog with the refusal in words and "Dismiss" ("Drag and drop shows
  nothing the hub has not answered").
- `05-create` - the dialog "Create a sprint" with its optional name and goal, a sheet on a phone ("Phone"; section 4:
  the name is sealed, the hub numbers the sprint).
- `06-complete` - the dialog "Complete Checkout sprint": where its open tasks go, the backlog or a planned sprint
  (section 4: "completing a sprint moves its open tasks").
- `07-completed` - the backlog after the completion: the hub's count of the tasks it moved said in words, the sprint
  gone from the open ones ("Tokens, light and dark"; C9).
- `08-start` - the dialog "Start Fraud checks" with its first and last day, two weeks from today as proposed (section
  4: one active sprint per board).
- `09-board-sprint` - the board of the Scrum board: its sprint choice, the link to the backlog and the hub's sprint
  health of the active sprint, its days, goal and the tasks and points to do, in progress and completed (section 4:
  "sprint health"; section 3: the board of a sprint).
- `10-task-sprint` - the section "Sprint and story points" of the task page, opened for a change (section 1: the facts
  of a task; "Phone": one column).
- `11-capture-plan` - "Create" with the sprint of the chosen topic and the story points (section 4: a task planned
  when it is captured).
