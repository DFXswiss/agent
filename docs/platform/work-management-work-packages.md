# Work management: the work packages WM-01 … WM-26

Rule [E-74](KONZEPT.md#e-74), design [ADR-906](adr/906-work-management.md). This document lists the packages that
build the design: what each does, the section of ADR-906 it implements, what it depends on, the areas it touches, its
database changes, the tests it owes, and which packages run in parallel. WM-00 was the design itself (ADR-906 and the
specification sections it names).

## 1. Rules for every package

1. **One topic, one pull request**, opened as a draft with a signed initial commit before the first file is written
   (`CONTRIBUTING.md`); title `<8 hex of the session> - <sentence>`. After the draft is open and before the first
   code, the package looks for parallel work on its areas (open pull requests, section 5 of this document) and
   coordinates instead of colliding.
2. **Behind the switch.** Everything a package adds is reachable only while `work_management` is on (ADR-906 §11): on
   in DEV and for local hubs, off in STG and production. The switch gates routes, fields, parameters, kinds, jobs
   and the user interface; it does not gate what the hub maintains: ranks, `status_at` and the report projections
   are kept for every task in every environment from their migration on, so switching on needs no data step. A
   package tests both states: its function switched on, and switched off the `404`, the refused new fields and
   parameters, the unchanged old behaviour, and that what the hub maintains is still maintained.

   **Rights (rule 2a).** A package changes a task only with `task:write` on it; an act over several tasks changes
   those the caller may write and answers the number left; no list, count, figure, run list or notification names or
   counts a task of a workgroup the caller or recipient does not read (ADR-906, Context; test WM-HUB-rights).

   **Reuse (rule 2b).** A package adds no route that writes a field of a task, lists tasks or counts them: it extends `PUT
   /v1/tasks/{task}/fields`, `GET /v1/workgroups/{wg}/tasks` and `GET /v1/orgs/{org}/tasks/counts`. Every other new
   element it adds is in the table "New beside an existing element" of ADR-906 §12 or gets its row there, with the
   existing element (file and line) and the different job, in the same pull request (REVIEW.md, "Deviation").
3. **Contracts are additive** (ADR-027 §3): a separate commit with fixtures (valid and invalid) and the note
   `contracts/changes/<package id>.md`. An older client and an older hub stay green (ADR-906, "Additive contracts").
4. **Migrations** follow ADR-504: created with `python scripts/new_migration.py hub <name> --purpose "<one line>"`,
   named by their full stem, `-- requires: <stem>` where one builds on another, never a change of a migration on
   `develop`. A migration contains no `DELETE`, `TRUNCATE` or `DROP` of a table or column that holds data (E-66).
   Every new column is classified in `e2e/platform/checks/hub_columns.py` (ADR-046) and every new table gets, in the
   same change, its place in `agent_hub.storage.history` and `agent_hub.backup.tables` – the place section 4 names
   for it under "Storage": `HISTORY` with the trigger `<table>_history` where a route overwrites values, the class
   `kept` where the hub only sets columns once, `cursor`, `projection`, or append-only (02-data-model.md §2.10). No
   table is left without one, and the code of a package never deletes a row, sets a set-once column twice or to
   NULL, or updates an append-only table (test WM-HUB-nodelete).
5. **Database terms.** A package posts its database changes in its pull request in the columns of section 4: table,
   object, kind of object, exact type, NULL, default, foreign-key target, kind of change. The tables of section 4 are
   the plan; the pull request posts what it built.
6. **Tests** (complete coverage is mandatory, `CONTRIBUTING.md`): hub tests against a real PostgreSQL through the
   real routes (every line and branch of the new hub code, each refusal, each bound, the switch off); contract tests
   (schemas, fixtures, the vectors a package adds); web unit tests (Vitest, the thresholds of the web suite);
   end-to-end tests (Playwright against the real hub) at the desktop and the phone size; agent tool tests against the
   hub double and the real hub, including the MCP `run`. Before Review 1 only targeted tests run; the heavy suites
   start by hand, on a person's order (ADR-889).
7. **Parity.** A package that adds a route a browser calls adds its rows to `agent-parity.md` (Actions and Routes),
   its command to `agent-platform` and an example to the guide in the same change, or – a hub package before its web
   package – the command alone; `tests/platform/test_agent_parity.py` stays green.
8. **Web packages** build pages from `web/src/ui/calm/` and `web/src/ui/work/`, keep C1–C14 without an entry in
   `web/e2e/volume/calm-allow.ts`, add every new route to 06-web.md §2.4, to `web/tests/ui/one-place.test.tsx` and to
   the volume suite's routes, change the German and the English catalog in step, and work in both themes.
9. **Design acceptance of a web package.** The pull request shows screenshots of every new screen and dialog in
   light and dark, at 1470 × 923 and at 390 × 844, with the empty state, a filled state and an error state. The
   package takes them itself: its own Playwright specs (`web/e2e/work/screens/`, a targeted run of those files
   against a local hub in the package's work VM) write the images, the session brings them into its workspace
   outside the checkout and attaches them to the pull request in a comment (uploaded with the platform browser).
   They are not CI artefacts: no package starts a heavy suite for them (ADR-889), and they are not committed. The
   reviewers check them against ADR-906 §10 and the design section of E-74: structure familiar to a Jira user, no
   Atlassian name, logo, icon or font and not that tracker's pairing of type icons and colours, consistent spacing
   and type, contrast, focus, the phone layout.
10. **Specification.** A package turns the "planned" marks of the sections it builds into the built state (the
    heading keeps `ADR-906`, the mark names the package as built) and updates the old statements its change touches
    (REVIEW.md, "A changed rule, an old text").

## 2. The packages

"Hub" stands for hub, contracts and agent tool in one pull request; "Web" for the web client.

| ID | Title | ADR-906 | Kind | Depends on |
|---|---|---|---|---|
| WM-01 | Feature switch and extension points | §11 | Hub, Web | – |
| WM-02 | Workflows, statuses, transitions, resolution | §1 | Hub | WM-01 |
| WM-03 | Issue types, hierarchy, keys per topic | §2 | Hub | WM-02 |
| WM-04 | Theme: light and dark for the whole client, semantic tokens | §10.6 | Web (one hub setting) | WM-01 |
| WM-05 | Rank and boards | §3 | Hub | WM-02, WM-03 |
| WM-06 | Work kit of the web client: lozenge, icons, avatar, card, drag and drop | §10.6, §10.7, §3.8 | Web | WM-04 |
| WM-07 | Sprints, backlog, story points; the sprint choice and figures of the board view | §4, §3.5 | Hub | WM-03, WM-05, WM-16a |
| WM-08 | Task page: two columns, status button, type, parent, children, keys | §1, §2, §10.5 | Web | WM-02, WM-03, WM-06 |
| WM-09 | Start and due date, timeline data | §5 | Hub | WM-02, WM-03, WM-05, WM-16a |
| WM-10 | Query language: grammar, vectors, `where` on the list and count routes, agent tool | §6 | Hub | WM-02, WM-03, WM-05, WM-07, WM-09, WM-16a, WM-16b |
| WM-11 | Query language in the web client, saved filters | §6 | Web | WM-10 |
| WM-12 | Report projections and report routes | §7.1, §7.2 | Hub | WM-02, WM-07, WM-16b |
| WM-13 | Reports in the web client | §7.2, §10.11 | Web | WM-12, WM-18 |
| WM-14 | Automation rules, runs, offers | §8 | Hub | WM-02, WM-03, WM-07, WM-09, WM-10, WM-16a |
| WM-15 | Automation in the web client: rules of a project and of the organization, runs, the offer on the task | §8, §10.1, §10.11 | Web | WM-14, WM-08, WM-19 |
| WM-16a | Watchers, notifications, mentions | §9.1–§9.4 | Hub | WM-01 |
| WM-16b | Time logging and estimates | §9.5–§9.7 | Hub | WM-03 |
| WM-17 | Watchers, notifications, mentions and time tracking in the web client | §9 | Web | WM-16a, WM-16b, WM-08 |
| WM-18 | Navigation: projects, the project's views, header search and "Create" | §10.1–§10.4 | Web | WM-03, WM-06 |
| WM-19 | Project settings, the workflow editor, the organization's issue types | §1, §2, §3, §10.1 | Web | WM-02, WM-03, WM-05, WM-18 |
| WM-20 | Status board | §3, §10.11 | Web | WM-05, WM-08, WM-18 |
| WM-21 | Backlog and sprints, the sprint choice of the board | §4, §10.11 | Web | WM-07, WM-20 |
| WM-22 | Timeline | §5, §10.11 | Web | WM-09, WM-08, WM-18 |
| WM-23 | Keyboard shortcuts, command palette, bulk edit | §10.8–§10.10 | Web, agent tool (one hub setting) | WM-08, WM-18 |
| WM-24 | Dashboards and gadgets | §7.3 | Web, agent tool | WM-11, WM-13 |
| WM-25 | Tickets keep working: table columns, grouping, history and import for the new fields | §1–§5, §9 | Web, agent tool | WM-03, WM-07, WM-09, WM-16a, WM-16b |
| WM-26 | Acceptance: the eight flows end to end, screenshots, the specification marked built | all | E2E | all |

WM-16 of the first draft is two packages, WM-16a and WM-16b, so that the part every later package needs
(notifications) is early and the part that needs the hierarchy (time on a parent) waits for it.

**Why each dependency** (checked package by package against what its scope reads or extends):

| Package | Needs | Because |
|---|---|---|
| WM-03 | WM-02 | it registers the transition condition `children_completed` in WM-02's catalog and maps the status on a topic move |
| WM-05 | WM-02; WM-03 | columns are statuses of a workflow; the swimlane `epic` reads `parent_id`, a card carries type and key |
| WM-07 | WM-05; WM-03; WM-16a | a sprint belongs to a board and extends the board view; sub-tasks follow their parent, an epic is in no sprint; `sprint.state` is a notification kind |
| WM-09 | WM-03, WM-05; WM-02; WM-16a | the timeline lists epics and their children by rank; `due_date_required` is a transition condition; `task.due` is a notification kind |
| WM-16b | WM-03 | `time_children` sums over the children of a parent |
| WM-10 | WM-02 … WM-09, WM-16a, WM-16b | every hub field of the query is a column of one of them (`status`, `type`, `parent`, `key`, `rank`, `sprint`, `points`, `start`, `due`, `watcher`, the time fields) |
| WM-12 | WM-02, WM-07; WM-16b | the projections read status and sprint changes; `unit=time` and `seconds_delta` read the estimates |
| WM-14 | WM-10; WM-02, WM-03, WM-07, WM-09; WM-16a | a condition is a `where` tree; triggers and actions read statuses, children, sprints and due dates; `notify`, `add_watcher` and the offer use watchers and notification kinds |
| WM-08 | WM-02, WM-03; WM-06 | status button, type, parent, children, key; the kit |
| WM-15 | WM-14; WM-08; WM-19 | rules and runs; the offer and the runs on the task page; the organization pages of WM-19 |
| WM-17 | WM-16a, WM-16b; WM-08 | their routes; the detail column |
| WM-18 | WM-03; WM-06 | projects are topics with keys, "Create" gets type and parent; the kit |
| WM-19 | WM-02, WM-03, WM-05; WM-18 | workflows, types and key, board configuration; the navigation |
| WM-20 | WM-05; WM-08; WM-18 | the board view; the card opens the task page and uses its status menu; the navigation |
| WM-21 | WM-07; WM-20 | sprints and backlog; the board gets its sprint choice, and both share rows and drag |
| WM-22 | WM-09; WM-08, WM-18 | the timeline data; the task page behind a bar; the navigation |
| WM-23 | WM-08, WM-18 | shortcuts act on the task page and the lists; the palette lists the places |
| WM-13, WM-11, WM-24, WM-25 | as in the table | the hub package of each, and the pages they extend |

Switching the feature on in STG and then in production is not a package: each is a one-line change of
`src/agent_hub/features.json` in a pull request of its own, after WM-26 (ADR-906 §11 item 5).

### Parallel groups

A package starts when everything it depends on is merged. The waves below are the earliest start; the packages of one
wave run in parallel.

| Wave | Packages |
|---|---|
| 1 | WM-01 |
| 2 | WM-02, WM-04, WM-16a |
| 3 | WM-03, WM-06 |
| 4 | WM-05, WM-08, WM-16b, WM-18 |
| 5 | WM-07, WM-09, WM-17, WM-19, WM-20, WM-23 |
| 6 | WM-10, WM-12, WM-21, WM-22, WM-25 |
| 7 | WM-11, WM-13, WM-14 |
| 8 | WM-15, WM-24 |
| 9 | WM-26 |

Shared files and how the parallel packages avoid each other:

- **The task fields.** WM-01 turns the field handling of `src/agent_hub/tasks/fields.py` into a discovered extension
  point (`<area>/task_fields.py:FIELDS`, ADR-027 §4: files are added, lists are never edited), with today's four
  fields as its first entries and unchanged behaviour. A field entry names its check, its audit value, whether a
  change of it notifies the watchers (`task.changed`, used once WM-16a is merged) and what a move to another topic
  does to it. WM-02, WM-03, WM-05, WM-07, WM-09 and WM-16b each add a file.
- **The transition conditions.** WM-02 builds the catalog as a discovered extension point too
  (`<area>/conditions.py:CONDITIONS`); WM-03 adds `children_completed`, WM-07 `points_required`, WM-09
  `due_date_required`.
- **`task_row`** (`contracts/api/objects.json`) and the fields request gain properties in six packages. Each adds its
  own properties in its own commit; a conflict there is merged, never rebased over (`CONTRIBUTING.md`).
- **`PUT /v1/me/settings`** gains `theme` (WM-04), `work_notifications` (WM-16a) and `shortcuts` (WM-23).
- **The notification kinds**: WM-16a adds every kind of ADR-906 (§8 and §9) to the check constraint at once and
  builds the one function that writes a notification about a task (recipient reads the task, not the actor, no
  second unread one); WM-07 (`sprint.state`), WM-09 (`task.due` and its daily job) and WM-14 (`task.agent_offer`,
  `automation.notice`) call it and change no constraint.
- **The board view** is built by WM-05 without sprints; WM-07 adds the sprint choice and the sprint and points
  figures to it, in the hub and the contract.
- **Web**: WM-06 owns `web/src/ui/work/`; a later web package that needs a building block to do more changes it in a
  small pull request of its own first (the rule of the calm pages). WM-18 owns the navigation, the routes file of the
  new screen area `web/src/ui/screens/work/` and the header items; the page packages add their screens below it.

## 3. Scope, areas and tests per package

### WM-01 – Feature switch and extension points

- **Scope:** `src/agent_hub/features.json` and `agent_hub.features` (schema, the environment of the hub, `enabled()`),
  its twin test with `agent_runner.github.approval_policy.environment_of` over `contracts/vectors/environment.json`;
  `features` in `GET /v1/config`; the route guard that answers `404` for a route of a switched-off feature; the task
  field extension point at the hub; in the web client `core/work/features.ts` (the switch from the configuration) and
  the guard of routes and navigation entries; in the agent tool the shared refusal "work management is switched off
  on this hub".
- **Areas:** `src/agent_hub/features*`, `src/agent_hub/config_api/`, `src/agent_hub/tasks/fields.py`,
  `contracts/api/config.response.json`, `web/src/core/work/`, `src/agent_platform/`.
- **Database:** none.
- **Tests:** hub (file forms, each environment, the guard, the unchanged fields route with full coverage of the
  changed functions); contract (config response old and new); web unit (guard); agent tool (refusal).

### WM-02 – Workflows, statuses, transitions, resolution

- **Scope:** ADR-906 §1 completely: tables, the trigger `task_status_sync` (which also keeps `status_at`, whatever
  the switch says), the workflow routes, the status change through the fields route with `status_id`,
  `transition_id` and `resolution_id` (no transition route), the read `GET /v1/tasks/{task}/transitions`, the
  conditions that need only existing data (`assignee_required`, `resolution_required`, `actor_in`,
  `blockers_completed`, `no_agent_working`; the conditions over children, points and dates are registered by WM-03,
  WM-07 and WM-09 with their columns), the hub's own status changes (also while a workflow change is pending), the
  status and resolution of a task that moves to another topic (§1 item 14), the job `work.workflow_change`, the kind
  `workflow.profile`, audit, the commands `workflow …`, `topic workflow set`, `task transition(s)`, `task edit
  --topic --status`.
- **Areas:** `src/agent_hub/work/workflows/`, `src/agent_hub/tasks/` (a field file, the status paths of close, reopen
  and first prompt), `src/agent_hub/db/migrations/`, `contracts/`, `src/agent_platform/workflows.py`.
- **Tests:** hub (every rule of §1 items 1–14, both writers of `status`, the trigger against the previous release's
  statements, archive with and without `move_to`, the bounds, the change job with a restart in the middle and with
  a status change of the hub during it, an old client's requests unchanged with the default workflow and refused
  with the new codes only under an own workflow, a topic move with and without `status_id`; WM-HUB-workflow,
  WM-HUB-topic-move, WM-HUB-rights, WM-HUB-nodelete); contract; agent tool.

### WM-03 – Issue types, hierarchy, keys per topic

- **Scope:** ADR-906 §2: type columns and tables, parent and its level rules, `children` with progress over the
  readable children, the epic colour, the start of a topic's keys (`POST …/keys/start`, with adoption of an
  existing list; no migration assigns a key), the counter and `task_key`, a key for every task that gets a topic
  with keys, the key, type and sub-tasks of a task that moves to another topic (§1 item 14, §2 item 6), key
  resolution by a current or an ended key, the kinds `type.profile` and `topic.work`, the condition
  `children_completed`, the commands.
- **Areas:** `src/agent_hub/work/types/`, `src/agent_hub/work/keys/`, a task field file, a condition file,
  migrations, `contracts/`, `src/agent_platform/issuetypes.py`, `topickeys.py`, the `--task` resolver of the agent
  tool (keys and `#number`).
- **Tests:** hub (levels in every combination, a type change with children, the 500 bound, the start with and
  without items, repeated, and with tasks in workgroups the caller does not read, the counter under concurrent
  creations, a move between topics and back, ended keys resolving and never given again, a type the target does not
  offer, sub-tasks moving with their parent, unreadable parents and children not counted; WM-HUB-types-keys,
  WM-HUB-topic-move, WM-HUB-rights, WM-HUB-nodelete); contract; agent tool (dry run and apply of `topic key set
  --adopt-field`, its sentence about tasks it cannot read, `--task KEY-1` everywhere).

### WM-04 – Theme

- **Scope:** ADR-906 §10 item 6: the scales as CSS variables with a light and a dark set, the semantic surface
  tokens, the setting `theme` (`system`, `light`, `dark`) with its hub column and the control in "Preferences", every
  existing screen checked in dark (surfaces that used a literal white), the charts and the dark blocks that stay
  dark, the contrast pass of the end-to-end suite in both themes.
- **Areas:** `web/tailwind.config.*`, `web/src/index.css`, `web/src/ui/` (class changes only), `web/src/ui/settings/
  sections/`, `src/agent_hub/me/`, `contracts/api/me-settings*`, 06-web.md §12.3a.
- **Tests:** web unit (theme choice, system changes); end-to-end (axe contrast on every route in both themes, the
  setting on a second browser); hub (the setting).
- **Note:** a change of presentation only; it touches many screens and conflicts with every open web pull request,
  so it starts early and merges fast.

### WM-05 – Rank and boards

- **Scope:** ADR-906 §3 at the hub: `task.rank` with its backfill, the trigger `task_rank` (every new task, whatever
  the switch says, under the lock of the organization's `task_counter` row) and the rank module, the write-only
  `rank` of the fields route (alone or with `status_id`, one transaction), `POST /v1/tasks/rank` for several tasks,
  the audit rows `task.rank` and `task.rank_spread`, `order=rank`, boards, columns and the status map, the computed
  default board, the board view and the column pages without sprints (WM-07 adds the sprint choice and the sprint
  and points figures), swimlane keys, `over_limit`, the kind `board.profile` with pinned quick filters, the
  commands.
- **Areas:** `src/agent_hub/work/rank/`, `src/agent_hub/work/boards/`, a task field file, migrations, `contracts/`
  (with `vectors/rank.json`), `src/agent_platform/boards.py`.
- **Tests:** hub (midpoints and the spread against the vectors, concurrent moves, two and twenty tasks created at
  once in one organization with distinct ordered ranks, a task created with the switch off, 100 tasks, a rank
  request with one task the caller may not write, the default board of the default and of an own workflow, a status
  in no column, the completed window, lanes, readable workgroups only; WM-HUB-rank-board, WM-HUB-rights,
  WM-HUB-nodelete); contract; agent tool.

### WM-06 – Work kit of the web client

- **Scope:** `web/src/ui/work/`: `Lozenge` (extends the calm `StateLabel`), `TypeIcon`, `PriorityIcon`, `Avatar`,
  `KeyLink`, `Card`, `Progress`, the icon data with the licence note, the drag-and-drop layer (pointer, touch and
  keyboard, live announcements, reduced motion) over `@dnd-kit` with its decision note; a kit page for the
  screenshots.
- **Tests:** web unit (every component and state, the keyboard drag); end-to-end (the kit page in both themes and
  sizes, axe).

### WM-07 – Sprints, backlog, story points

- **Scope:** ADR-906 §4 at the hub: sprints and their routes, `task.sprint_id` and `task.points` through the fields
  route (no sprint-tasks route), start, complete with the move of the open tasks the caller may write and the
  answer `{moved, left}`, the backlog answer (open tasks in no sprint or in a closed one) and its pages, the sprint
  of a task that moves to another topic, kanban `backlog_split`, **the sprint choice `?sprint=` and the sprint and
  points figures of the board view and its column pages** (hub and contract of WM-05's routes), the kind
  `sprint.profile`, the condition `points_required`, the notification `sprint.state` through WM-16a's function, the
  commands.
- **Areas:** `src/agent_hub/work/sprints/`, `src/agent_hub/work/boards/` (the view), a task field file, a condition
  file, migrations, `contracts/`, `src/agent_platform/sprints.py`.
- **Tests:** hub (one active sprint under concurrent starts, complete into the backlog and into a sprint as a caller
  who may write every open task and as one who may not, sub-tasks follow their parent, the board view by sprint,
  bounds, a closed sprint refuses changes; WM-HUB-sprint, WM-HUB-topic-move, WM-HUB-rights, WM-HUB-nodelete);
  contract; agent tool.

### WM-08 – Task page

- **Scope:** ADR-906 §10 item 5 and the web parts of §1 and §2: the two-column Details tab, the status button with
  the hub's transitions and refusals, the resolution dialog, type, parent picker, children with progress, the epic
  badge, keys in the title, the rows, the links and the browser tab, the key links in chat and whiteboard texts.
- **Areas:** `web/src/ui/screens/task/`, `web/src/core/work/`, `web/src/ui/task-tabs/chat/` (key links),
  06-web.md §5.2b.
- **Tests:** web unit; end-to-end desktop and phone (a custom workflow walked on the task page, a refused transition,
  a sub-task created under a story, an epic's progress, a task moved to a project with another workflow).
- **Inventory (owed in the pull request, REVIEW.md "Calm pages"):** every piece of information and every control of
  the Details tab of 06-web.md §5.2b with its place afterwards, by the plan of ADR-906 §10 item 5: "About this task"
  (number and title to the head of the content; workgroup, created by and when, last change and the link to Costs
  to the block "Details" of the detail column; the agent's one state stays in the head), "Consumption" (behind a
  disclosure of the detail column, the same link), "Fields" (status as the status button; urgency, person, topic,
  GitHub organisation and repository in the detail column; the description on the left), "Model" (its own block of
  the detail column, the same control), "Custom fields and labels" (the fields on the left, the labels in the
  detail column, the same editors and dialogs), "Links" (left), "Pull requests" (the link in "Details"), the "being
  unlocked" line (above both columns). The tab shows no activity list: the tab "History" stays the one place of the
  task's changes. A missing or wrong row of the inventory is a review defect.

### WM-09 – Start and due date, timeline data

- **Scope:** ADR-906 §5 at the hub: the two columns, filters and `order=due`, the timeline route with epics and
  children by rank, spans and late links, the condition `due_date_required`, the notification `task.due` with the
  daily job `work.due` through WM-16a's function, the commands.
- **Tests:** hub (the date check, spans from the children the caller reads, late links, the window bound, `task.due`
  only to an assignee who reads the task; WM-HUB-timeline, WM-HUB-rights); contract; agent tool.

### WM-10 – Query language at the hub and in the agent tool

- **Scope:** ADR-906 §6: `contracts/query/` (grammar, fields, errors), `contracts/vectors/query.json`, the Python
  parser, resolver, splitter and completion (`src/agent_platform/query/`); at the hub **no new route**: the filter
  `where` on `GET /v1/workgroups/{wg}/tasks`, on its device twin and on `GET /v1/orgs/{org}/tasks/counts`, the
  counts' `group_by` and `groups`, with the compiler of the tree (`src/agent_hub/work/where/`); `list_tasks` with
  `query`; the kind `filter.profile`; the commands `task search`, `task list|overview --query` and `task filter …`,
  which list several workgroups as the tool does today.
- **Tests:** contract (every vector parses in Python; the grammar file and the fields file agree with the parser's
  tables; the changed request and response schemas with old and new fixtures); hub (WM-HUB-where: every field and
  operator against real rows, every function, combined with the existing filters, orders and cursors, the unchanged
  answers without `where`, the bounds, the statement timeout, readable workgroups only, an injection attempt in
  every value position); agent tool (split and bounded scan, merge over workgroups, saved filters).

### WM-11 – Query language in the web client

- **Scope:** the TypeScript parser, resolver, splitter and completion (`web/src/core/query/`) against the same
  vectors; the switch "Filters | Query" of the dashboard, the query field with completion and inline errors, "Show as
  query", saved filters in the views menu, the query in the fragment.
- **Tests:** web unit (every vector; completion at every cursor case); end-to-end desktop and phone (a query with a
  hub part and a sealed part, the count of searched tasks, a saved shared filter on a second account).

### WM-12 – Report projections and routes

- **Scope:** ADR-906 §7 items 1 and 2: the two projections written with the audit rows whatever the switch says,
  their rebuilders (also over the rows from before the package), the five report routes with the units points,
  count and time, the commands `report …` and `sprint health`.
- **Tests:** hub (rebuild equals incremental for a scripted history; each report against a hand-computed sprint with
  scope changes, reopenings and a time zone east and west of UTC; bounds; a reader of some workgroups only); contract;
  agent tool.

### WM-13 – Reports in the web client

- **Scope:** `…/reports` with one figure per report and `…/reports/:report` with the chart (the existing chart
  wrapper), its data table and the sprint or range picker.
- **Tests:** web unit; end-to-end desktop and phone (a burndown of a sprint in progress, a velocity of three sprints,
  keyboard and data-table access to the chart).

### WM-14 – Automation rules at the hub

- **Scope:** ADR-906 §8: rules, events, the job `work.automation`, runs, offers, the triggers (subscribers of the
  hub's signals), the actions, **the rights of a rule** (it acts with the rights of its author `updated_by`, checked
  at every run; `not_permitted` where the author may not write the task or is no active admin any more), the run
  lists that hide runs on tasks the caller does not read, loop protection, the hub's disabling of a failing rule,
  the actor kind `automation` with `on_behalf_of`, the kind `automation.profile`, the notifications
  `task.agent_offer` and `automation.notice` through WM-16a's function, the commands.
- **Tests:** hub (WM-HUB-automation: every trigger, condition and action; the three template rules end to end at the
  hub; a rule on a task its author may not write changes nothing and is recorded `not_permitted`; a rule whose
  author lost the admin role; a named recipient who does not read the task gets nothing; the run lists as a caller
  who reads only some tasks; depth, the same-rule guard, both throttles, the 20 failures; an offer ended by a start;
  the job after a restart with open events; WM-HUB-rights, WM-HUB-nodelete); contract; agent tool.

### WM-15 – Automation in the web client

- **Scope:** the rules of a project at `…/settings/automation` and `…/automation/all`, the rules of the
  organization at `/o/:org/automation` and `…/all`, the rule dialog trigger → condition → action with the templates
  and the line whose rights the rule acts with, the runs at `…/automation/runs` and `…/runs/all` of each, the runs
  of a task as entries of its History tab, the offer on the task page and in the notification; each route in the
  one-place check.
- **Tests:** web unit; end-to-end desktop and phone (a template rule set up and seen running; an offer accepted; a
  run `not_permitted` shown with its sentence).

### WM-16a – Watchers, notifications and mentions at the hub

- **Scope:** ADR-906 §9 items 1–4: `task_watcher`, `task_mention`, their routes, automatic watching, the one
  function that writes a notification about a task (only for a recipient who reads it, never for the actor, no
  second unread one), the kinds `task.assigned`, `task.status`, `task.changed` and `task.mentioned`, every kind of
  §8 and §9 in the check constraint, the preferences, the commands. The kinds `sprint.state`, `task.due`,
  `task.agent_offer` and `automation.notice` are written by WM-07, WM-09 and WM-14 through that function.
- **Tests:** hub (WM-HUB-watch: who is notified of what and who is not, the acting person, an unread one coalesced,
  preferences, a watcher or assignee who does not read the task, a mention of a reader and of a non-reader,
  repeated; WM-HUB-rights, WM-HUB-nodelete); contract; agent tool.

### WM-16b – Time logging and estimates at the hub

- **Scope:** ADR-906 §9 items 5–7: `work_log` and its routes, the two estimate columns through the fields route, the
  kind `task.worklog`, `time` and `time_children` on the task row, the commands.
- **Tests:** hub (WM-HUB-time: a voided and replaced log, each `adjust`, sums on a parent over the children the
  caller reads, another person's log; WM-HUB-nodelete); contract; agent tool.

### WM-17 – Watchers, notifications, mentions and time tracking in the web client

- **Scope:** the watch control and the watcher list, the sentences of the new notification kinds, the preferences in
  "Preferences", the mention picker in the chat composer and the whiteboard, "Log work" and the time-tracking block of
  the detail column.
- **Tests:** web unit; end-to-end desktop and phone (a mention notifies a second account; work logged and the
  remaining estimate lowered).

### WM-18 – Navigation, projects, search and "Create"

- **Scope:** ADR-906 §10 items 1–4: `/o/:org/p` and `/o/:org/p/all`, the redirect `/o/:org/p/:topic`, the third level
  in the sidebar and the page bar, the header search (key jump, title search; a query once WM-11 is merged) and
  "Create" with the capture form as dialog and sheet, extended by type and parent (WM-21 adds sprint and points to
  it, WM-22 the dates), the label "Situations" for the dashboard's board mode, the routing table, the one-place
  check. **The word:** every text for a project comes from the catalog keys `work.project.*`, which read "Thema /
  Topic" until decision D-906-1; no "Projekt / Project" is written into a catalog, a test or an address by this
  package, so the decision is one change of catalog entries.
- **Tests:** web unit; end-to-end desktop and phone (create an epic, a story below it and a sub-task from three
  different pages; jump to a key).

### WM-19 – Project settings, the workflow editor, the organization's issue types

- **Scope:** `…/settings` (the start of the keys and the prefix, workflow in use, link to the fields dialog),
  `…/settings/types` (which types the project offers), `…/settings/board` (columns, status map, limits, swimlane,
  estimate, mode, quick filters and which are pinned), `/o/:org/workflows`, `…/all` and
  `/o/:org/workflows/:workflow` (statuses by category, transitions as a table with conditions, resolutions, archive
  with `move_to`), the dialog that assigns a workflow with its mapping, `/o/:org/issue-types` and `…/all` (the one
  place where the organization's own types are created and edited); each route in the one-place check, the three
  organization pages as pages of the category "Organization".
- **Tests:** web unit; end-to-end desktop and phone (a workflow with a fourth status and a condition built, assigned
  with a mapping, a board column mapped to it).

### WM-20 – Status board

- **Scope:** ADR-906 §3 in the web client: `…/board` (summary, columns with ten cards, "Show all", swimlanes as
  closed disclosures with `…/board/lanes` for more than ten, WIP marks, the board switch), `…/board/:column`, the
  filter bar of §3 item 8a (the search and the pinned quick filters visible, never more than three controls with
  the sprint choice WM-21 adds; everything else behind "More filters" with its count, chips, "Reset", the state in
  the address), drag between columns with dimmed targets and drop zones per status as one request of the fields
  route, reorder, the keyboard drag and "Move to …", the phone layout with one column.
- **Tests:** web unit; end-to-end desktop and phone (cards moved through a custom workflow by pointer, by keyboard
  and by the menu; a refused drop; a column over its limit; a board with ten quick filters shows three controls and
  the rest behind "More filters"; the volume suite's calm check with 500 cards and with thirty swimlanes).

### WM-21 – Backlog and sprints

- **Scope:** `…/backlog` and `…/backlog/all`: ranking and planning by drag (the fields route, one request per task),
  creating, editing, starting and completing a sprint with the dialogs (goal, dates, where open tasks go, and after
  completing how many moved and how many the hub left), points on the rows and their sums, the sprint choice and the
  sprint and points figures of the board (WM-20's page), sprint and points in the "Create" form.
- **Tests:** web unit; end-to-end desktop and phone (plan a sprint from the backlog, start it, complete it with open
  tasks).

### WM-22 – Timeline

- **Scope:** `…/timeline` and `…/timeline/all`: epics with their children, bars from the hub's spans, dependency
  arrows with the late mark, drag and keyboard editing of dates, zoom and paging of the window; the two dates in
  the "Create" form.
- **Tests:** web unit; end-to-end desktop and phone (epics seen on the timeline, a bar moved, a late dependency
  marked; no sideways scroll of the document).

### WM-23 – Keyboard shortcuts, command palette, bulk edit

- **Scope:** ADR-906 §10 items 8–10: the shortcut registry and its help, the setting `shortcuts`, the command
  palette, bulk edit without a bulk route – the checkboxes and the bulk bar of the table and the backlog list and
  the command `task bulk` send the existing request of each change once per task, one at a time, wait out the
  hub's rate limit and report a result per task.
- **Tests:** hub (the setting); web unit; end-to-end (each shortcut, none while typing, switched off; a bulk status
  change of ten tasks of which the hub refuses one, the result per task; stopped between two tasks); agent tool
  (`task bulk` against the hub double: the requests it sends, a refusal, a rate limit).

### WM-24 – Dashboards and gadgets

- **Scope:** ADR-906 §7 item 3: the kind `dashboard.profile`, `/o/:org/dashboards`, `…/all` and one dashboard as a
  calm page: at most six figure gadgets as its summary (each a value of the hub; a query with a client rest is
  refused as a figure) and at most ten panel gadgets as one-line rows with closed disclosures (`?open=`); add,
  configure, move and remove a gadget, share; the commands `dashboard …`.
- **Tests:** contract; web unit; end-to-end desktop and phone (a dashboard with the four gadgets of the order:
  "Assigned to me" as a figure, filter results, a pie and sprint health as panels; a dashboard with six figures and
  ten panels passes C2 and C14 at both sizes with nothing opened); agent tool.

### WM-25 – Tickets keep working with the new fields

- **Scope:** the table's columns, sort and filters for type, key, parent, sprint, points, dates, estimates and the
  status name; grouping by type, sprint, epic and status name; the history entries of the new fields and of a rule's
  changes; `task import` and `task list|show|overview` with the new columns; saved views that name the new columns.
- **Tests:** web unit; end-to-end (an existing saved view and an import file from before the feature behave
  unchanged; a file with the new columns imports); agent tool (import dry run, apply, re-run).

### WM-26 – Acceptance

- **Scope:** one Playwright test per flow of E-74, each at the desktop and the phone size, each with its screenshots
  in both themes: (1) create an epic with stories and sub-tasks; (2) plan a sprint from the backlog; (3) start it;
  (4) move cards on the board through a custom workflow; (5) see the burndown; (6) find tasks with a query; (7) see
  the epics on the timeline; (8) set up one automation rule and see it run. A ninth test runs an existing
  organization's data from before the feature (tasks, a saved view, an import file) through the switched-on client
  unchanged. The package marks the specification sections as built, sets rule E-74 to built and removes its row of
  open deviations.
- **Tests:** `web/e2e/work/acceptance-0N-<slug>.spec.ts`; the agent tool's twin of each flow as one scripted test
  against the real hub (parity).

## 4. Database changes

Every table is in the schema `hub`. "PK" names the primary key. Times are `timestamptz`, IDs `uuid`; an
organization, user or topic ID has no foreign key (an organization and a user as on `hub.task`; a topic is the `ref`
of an event). "Change" is one of: new table, new column, new index, new constraint, new trigger, changed constraint,
backfill.

**Storage.** Below each package's table stands the place of every one of its tables in `agent_hub.storage.history`
(02-data-model.md §2.10): `HISTORY` (the trigger `<table>_history` with `hub.keep_row()`; a route overwrites
values), `kept` (only set-once columns are ever set), `cursor`, `projection`, or append-only. The new columns of
`task` are not added to the watched columns of `task_history`: each change of them is an audit row that names the
new value (`task.fields`, `task.rank`, `task.rank_spread`, `task.key`). `user_settings` and `notification` are in
`HISTORY` already.

### WM-02

| Table | Object | Kind | Type | NULL | Default | Foreign key | Change |
|---|---|---|---|---|---|---|---|
| `workflow` | – | table | – | – | – | – | new table |
| `workflow` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `workflow` | `org_id` | column | `uuid` | NOT NULL | – | – | new column |
| `workflow` | `version` | column | `integer` | NOT NULL | `1` | – | new column |
| `workflow` | `created_by` | column | `uuid` | NOT NULL | – | – | new column |
| `workflow` | `created_at` | column | `timestamptz` | NOT NULL | – | – | new column |
| `workflow` | `archived_at` | column | `timestamptz` | NULL | – | – | new column |
| `workflow` | `archived_by` | column | `uuid` | NULL | – | – | new column |
| `workflow` | `workflow_org` (`org_id`, `created_at` DESC, `id` DESC) | index | – | – | – | – | new index |
| `workflow_status` | – | table | – | – | – | – | new table |
| `workflow_status` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `workflow_status` | `workflow_id` | column | `uuid` | NOT NULL | – | `workflow(id)` | new column |
| `workflow_status` | `org_id` | column | `uuid` | NOT NULL | – | – | new column |
| `workflow_status` | `category` | column | `text`, CHECK in (`todo`, `inProgress`, `completed`) | NOT NULL | – | – | new column |
| `workflow_status` | `position` | column | `integer` | NOT NULL | – | – | new column |
| `workflow_status` | `initial` | column | `boolean` | NOT NULL | `false` | – | new column |
| `workflow_status` | `category_default` | column | `boolean` | NOT NULL | `false` | – | new column |
| `workflow_status` | `archived_at` | column | `timestamptz` | NULL | – | – | new column |
| `workflow_status` | `workflow_status_initial` (`workflow_id`) WHERE `initial` AND `archived_at` IS NULL | unique index | – | – | – | – | new index |
| `workflow_status` | `workflow_status_default` (`workflow_id`, `category`) WHERE `category_default` AND `archived_at` IS NULL | unique index | – | – | – | – | new index |
| `workflow_transition` | – | table | – | – | – | – | new table |
| `workflow_transition` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `workflow_transition` | `workflow_id` | column | `uuid` | NOT NULL | – | `workflow(id)` | new column |
| `workflow_transition` | `from_status_id` | column | `uuid` | NULL | – | `workflow_status(id)` | new column |
| `workflow_transition` | `to_status_id` | column | `uuid` | NOT NULL | – | `workflow_status(id)` | new column |
| `workflow_transition` | `conditions` | column | `jsonb` (an array of condition objects, codes and IDs) | NOT NULL | `'[]'` | – | new column |
| `workflow_transition` | `position` | column | `integer` | NOT NULL | – | – | new column |
| `workflow_transition` | `archived_at` | column | `timestamptz` | NULL | – | – | new column |
| `workflow_transition` | `workflow_transition_pair` (`workflow_id`, COALESCE(`from_status_id`, the nil UUID), `to_status_id`) WHERE `archived_at` IS NULL | unique index | – | – | – | – | new index |
| `workflow_resolution` | – | table | – | – | – | – | new table |
| `workflow_resolution` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `workflow_resolution` | `workflow_id` | column | `uuid` | NOT NULL | – | `workflow(id)` | new column |
| `workflow_resolution` | `position` | column | `integer` | NOT NULL | – | – | new column |
| `workflow_resolution` | `is_default` | column | `boolean` | NOT NULL | `false` | – | new column |
| `workflow_resolution` | `archived_at` | column | `timestamptz` | NULL | – | – | new column |
| `topic_workflow` | – | table | – | – | – | – | new table |
| `topic_workflow` | `topic_id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `topic_workflow` | `org_id` | column | `uuid` | NOT NULL | – | – | new column |
| `topic_workflow` | `workflow_id` | column | `uuid` | NULL | – | `workflow(id)` | new column |
| `topic_workflow` | `change_pending` | column | `boolean` | NOT NULL | `false` | – | new column |
| `topic_workflow` | `updated_by` | column | `uuid` | NOT NULL | – | – | new column |
| `topic_workflow` | `updated_at` | column | `timestamptz` | NOT NULL | – | – | new column |
| `workflow_change` | – | table | – | – | – | – | new table |
| `workflow_change` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `workflow_change` | `org_id`, `topic_id` | columns | `uuid` | NOT NULL | – | – | new column |
| `workflow_change` | `from_workflow_id`, `to_workflow_id` | columns | `uuid` | NULL | – | `workflow(id)` | new column |
| `workflow_change` | `mapping` | column | `jsonb` (status ID or category → status ID or category) | NOT NULL | – | – | new column |
| `workflow_change` | `requested_by` | column | `uuid` | NOT NULL | – | – | new column |
| `workflow_change` | `requested_at` | column | `timestamptz` | NOT NULL | – | – | new column |
| `workflow_change` | `done_at` | column | `timestamptz` | NULL | – | – | new column |
| `task` | `status_id` | column | `uuid` | NULL | – | `workflow_status(id)` | new column |
| `task` | `resolution_id` | column | `uuid` | NULL | – | `workflow_resolution(id)` | new column |
| `task` | `status_at` | column | `timestamptz` | NOT NULL | – (set by the hub and the trigger) | – | new column, backfill: `closed_at` of a closed task, else `created_at` |
| `task` | `task_status_id` (`wg_id`, `status_id`, `last_activity_at` DESC, `id` DESC) WHERE `status_id` IS NOT NULL | index | – | – | – | – | new index |
| `task` | `task_status_sync` BEFORE INSERT OR UPDATE (keeps `status_id` valid for `status` and sets `status_at` on every change of either, whatever the feature switch says) | trigger | – | – | – | – | new trigger |
| `workflow`, `workflow_status`, `workflow_transition`, `workflow_resolution`, `topic_workflow` | `<table>_history` | trigger (`hub.keep_row()`) | – | – | – | – | new trigger |

Storage: `HISTORY` – `workflow` (`version`, `archived_at`, `archived_by` are overwritten by an edit, an archive and
its taking back), `workflow_status`, `workflow_transition`, `workflow_resolution`, `topic_workflow`; `kept` –
`workflow_change` (`done_at` set once; the number of moved tasks is the number of its audit rows, no counter
column).

### WM-03

| Table | Object | Kind | Type | NULL | Default | Foreign key | Change |
|---|---|---|---|---|---|---|---|
| `issue_type` | – | table | – | – | – | – | new table |
| `issue_type` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `issue_type` | `org_id` | column | `uuid` | NOT NULL | – | – | new column |
| `issue_type` | `level` | column | `text`, CHECK in (`epic`, `standard`, `subtask`) | NOT NULL | – | – | new column |
| `issue_type` | `icon` | column | `text`, CHECK in the 24 icon codes | NOT NULL | – | – | new column |
| `issue_type` | `color` | column | `text`, CHECK in the eight colour names | NOT NULL | – | – | new column |
| `issue_type` | `created_by` | column | `uuid` | NOT NULL | – | – | new column |
| `issue_type` | `created_at` | column | `timestamptz` | NOT NULL | – | – | new column |
| `issue_type` | `archived_at` | column | `timestamptz` | NULL | – | – | new column |
| `topic_type` | – | table | – | – | – | – | new table |
| `topic_type` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `topic_type` | `topic_id`, `org_id` | columns | `uuid` | NOT NULL | – | – | new column |
| `topic_type` | `issue_type` | column | `text`, CHECK in (`epic`, `story`, `task`, `bug`, `subtask`, `custom`) | NOT NULL | – | – | new column |
| `topic_type` | `type_id` | column | `uuid` | NULL | – | `issue_type(id)` | new column |
| `topic_type` | `position` | column | `integer` | NOT NULL | – | – | new column |
| `topic_type` | `hidden_at` | column | `timestamptz` | NULL | – | – | new column |
| `topic_type` | `topic_type_one` (`topic_id`, `issue_type`, COALESCE(`type_id`, the nil UUID)) | unique index | – | – | – | – | new index |
| `topic_key_counter` | – | table | – | – | – | – | new table |
| `topic_key_counter` | `topic_id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `topic_key_counter` | `org_id` | column | `uuid` | NOT NULL | – | – | new column |
| `topic_key_counter` | `last` | column | `bigint` | NOT NULL | `0` | – | new column |
| `task_key` | – | table | – | – | – | – | new table |
| `task_key` | `topic_id` | column, PK part | `uuid` | NOT NULL | – | – | new column |
| `task_key` | `number` | column, PK part | `bigint`, CHECK > 0 | NOT NULL | – | – | new column |
| `task_key` | `task_id` | column | `uuid` | NOT NULL | – | `task(id)` | new column |
| `task_key` | `org_id` | column | `uuid` | NOT NULL | – | – | new column |
| `task_key` | `assigned_at` | column | `timestamptz` | NOT NULL | – | – | new column |
| `task_key` | `ended_at` | column | `timestamptz` | NULL | – | – | new column |
| `task_key` | `task_key_current` (`task_id`) WHERE `ended_at` IS NULL | unique index | – | – | – | – | new index |
| `task_key` | `task_key_task` (`task_id`, `assigned_at` DESC) | index | – | – | – | – | new index |
| `task` | `issue_type` | column | `text`, CHECK in (`epic`, `story`, `task`, `bug`, `subtask`, `custom`) | NOT NULL | `'task'` | – | new column |
| `task` | `type_id` | column | `uuid` | NULL | – | `issue_type(id)` | new column |
| `task` | `parent_id` | column | `uuid` | NULL | – | `task(id)` | new column |
| `task` | `color` | column | `text`, CHECK in the eight colour names | NULL | – | – | new column |
| `task` | `task_type_custom`: (`issue_type` = `'custom'`) = (`type_id` IS NOT NULL) | check constraint | – | – | – | – | new constraint |
| `task` | `task_parent` (`parent_id`) WHERE `parent_id` IS NOT NULL | index | – | – | – | – | new index |
| `task` | `task_issue_type` (`wg_id`, `issue_type`, `last_activity_at` DESC, `id` DESC) | index | – | – | – | – | new index |
| `issue_type`, `topic_type` | `<table>_history` | trigger (`hub.keep_row()`) | – | – | – | – | new trigger |

Storage: `HISTORY` – `issue_type`, `topic_type`; `kept` – `task_key` (`ended_at` set once; a task that gets the
topic again gets a new row and a new number); `cursor` – `topic_key_counter`. The migration writes no row into
`task_key` or `topic_key_counter`: a topic's keys begin with `POST …/keys/start`.

### WM-04

| Table | Object | Kind | Type | NULL | Default | Foreign key | Change |
|---|---|---|---|---|---|---|---|
| `user_settings` | `theme` | column | `text`, CHECK in (`system`, `light`, `dark`) | NOT NULL | `'system'` | – | new column |

### WM-05

| Table | Object | Kind | Type | NULL | Default | Foreign key | Change |
|---|---|---|---|---|---|---|---|
| `task` | `rank` | column | `text` COLLATE `"C"`, CHECK `^[0-9a-z]{1,40}$` | NOT NULL (set NOT NULL after the backfill, in the same migration) | – (set by the trigger `task_rank` on insert) | – | new column, backfill per organization by `created_at`, `id` |
| `task` | `task_rank` (`org_id`, `rank`) | unique index | – | – | – | – | new index |
| `task` | `task_topic_rank` (`topic_id`, `rank`) WHERE `topic_id` IS NOT NULL | index | – | – | – | – | new index |
| `task` | `task_rank` BEFORE INSERT (a rank after the organization's last when none is given) | trigger | – | – | – | – | new trigger |
| `board` | – | table | – | – | – | – | new table |
| `board` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `board` | `org_id`, `topic_id` | columns | `uuid` | NOT NULL | – | – | new column |
| `board` | `mode` | column | `text`, CHECK in (`scrum`, `kanban`) | NOT NULL | `'kanban'` | – | new column |
| `board` | `swimlane` | column | `text`, CHECK in (`none`, `assignee`, `epic`, `urgency`) | NOT NULL | `'none'` | – | new column |
| `board` | `estimate` | column | `text`, CHECK in (`points`, `time`, `count`) | NOT NULL | `'points'` | – | new column |
| `board` | `completed_days` | column | `integer`, CHECK 1–365 | NOT NULL | `14` | – | new column |
| `board` | `backlog_split` | column | `boolean` | NOT NULL | `false` | – | new column |
| `board` | `position` | column | `integer` | NOT NULL | – | – | new column |
| `board` | `version` | column | `integer` | NOT NULL | `1` | – | new column |
| `board` | `created_by` | column | `uuid` | NOT NULL | – | – | new column |
| `board` | `created_at` | column | `timestamptz` | NOT NULL | – | – | new column |
| `board` | `archived_at` | column | `timestamptz` | NULL | – | – | new column |
| `board` | `board_topic` (`topic_id`, `position`) | index | – | – | – | – | new index |
| `board_column` | – | table | – | – | – | – | new table |
| `board_column` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `board_column` | `board_id` | column | `uuid` | NOT NULL | – | `board(id)` | new column |
| `board_column` | `position` | column | `integer` | NOT NULL | – | – | new column |
| `board_column` | `wip_max` | column | `integer`, CHECK > 0 | NULL | – | – | new column |
| `board_column` | `archived_at` | column | `timestamptz` | NULL | – | – | new column |
| `board_column_status` | – | table | – | – | – | – | new table |
| `board_column_status` | `id` | column, PK | `uuid` | NOT NULL | `gen_random_uuid()` | – | new column |
| `board_column_status` | `board_id` | column | `uuid` | NOT NULL | – | `board(id)` | new column |
| `board_column_status` | `column_id` | column | `uuid` | NOT NULL | – | `board_column(id)` | new column |
| `board_column_status` | `status_id` | column | `uuid` | NULL | – | `workflow_status(id)` | new column |
| `board_column_status` | `category` | column | `text`, CHECK in (`todo`, `inProgress`, `completed`) | NULL | – | – | new column |
| `board_column_status` | `ended_at` | column | `timestamptz` | NULL | – | – | new column |
| `board_column_status` | exactly one of `status_id`, `category` is set | check constraint | – | – | – | – | new constraint |
| `board_column_status` | `board_status_one` (`board_id`, `status_id`) WHERE `status_id` IS NOT NULL AND `ended_at` IS NULL; `board_category_one` (`board_id`, `category`) WHERE `category` IS NOT NULL AND `ended_at` IS NULL | unique indexes | – | – | – | – | new index |
| `board`, `board_column` | `<table>_history` | trigger (`hub.keep_row()`) | – | – | – | – | new trigger |

Storage: `HISTORY` – `board`, `board_column`; `kept` – `board_column_status` (`ended_at` set once; a changed map
ends the row and adds one). `task.rank` is a column of `task`, which is in `HISTORY`; it is not added to the watched
columns of `task_history`: a person's move is the audit row `task.rank` with the rank before and after, and a spread
of ranks, which changes no order, one audit row `task.rank_spread`. The trigger `task_rank` takes the row lock of the
organization's `task_counter` row before it reads the last rank, so two inserts of one organization never get the
same rank.

### WM-07

| Table | Object | Kind | Type | NULL | Default | Foreign key | Change |
|---|---|---|---|---|---|---|---|
| `sprint` | – | table | – | – | – | – | new table |
| `sprint` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `sprint` | `org_id` | column | `uuid` | NOT NULL | – | – | new column |
| `sprint` | `board_id` | column | `uuid` | NOT NULL | – | `board(id)` | new column |
| `sprint` | `number` | column | `integer`, CHECK > 0 | NOT NULL | – | – | new column |
| `sprint` | `state` | column | `text`, CHECK in (`future`, `active`, `closed`) | NOT NULL | `'future'` | – | new column |
| `sprint` | `start_date`, `end_date` | columns | `date` | NULL | – | – | new column |
| `sprint` | `started_at`, `completed_at` | columns | `timestamptz` | NULL | – | – | new column |
| `sprint` | `started_by`, `completed_by` | columns | `uuid` | NULL | – | – | new column |
| `sprint` | `position` | column | `integer` | NOT NULL | – | – | new column |
| `sprint` | `created_by` | column | `uuid` | NOT NULL | – | – | new column |
| `sprint` | `created_at` | column | `timestamptz` | NOT NULL | – | – | new column |
| `sprint` | `archived_at` | column | `timestamptz` | NULL | – | – | new column |
| `sprint` | `sprint_number` (`board_id`, `number`) | unique index | – | – | – | – | new index |
| `sprint` | `sprint_active` (`board_id`) WHERE `state` = `'active'` | unique index | – | – | – | – | new index |
| `sprint` | `start_date` ≤ `end_date`; `state` and the `started_*` / `completed_*` columns agree | check constraints | – | – | – | – | new constraint |
| `sprint` | `sprint_history` | trigger (`hub.keep_row()`) | – | – | – | – | new trigger |
| `task` | `sprint_id` | column | `uuid` | NULL | – | `sprint(id)` | new column |
| `task` | `points` | column | `numeric(5,1)`, CHECK 0 ≤ `points` ≤ 9999.5 and `points` × 2 is whole | NULL | – | – | new column |
| `task` | `task_sprint` (`sprint_id`, `rank`) WHERE `sprint_id` IS NOT NULL | index | – | – | – | – | new index |

Storage: `HISTORY` – `sprint` (dates, position, state and the archive mark are overwritten).

### WM-09

| Table | Object | Kind | Type | NULL | Default | Foreign key | Change |
|---|---|---|---|---|---|---|---|
| `task` | `start_date` | column | `date` | NULL | – | – | new column |
| `task` | `due_date` | column | `date` | NULL | – | – | new column |
| `task` | `task_dates`: `start_date` ≤ `due_date` when both are set | check constraint | – | – | – | – | new constraint |
| `task` | `task_due` (`wg_id`, `due_date`, `id`) WHERE `due_date` IS NOT NULL | index | – | – | – | – | new index |

### WM-12

| Table | Object | Kind | Type | NULL | Default | Foreign key | Change |
|---|---|---|---|---|---|---|---|
| `work_status_change` [P] | – | table | – | – | – | – | new table, filled from the audit rows by the rebuilder |
| `work_status_change` | `audit_seq` | column, PK part | `bigint` | NOT NULL | – | `audit(seq)` | new column |
| `work_status_change` | `task_id` | column, PK part | `uuid` | NOT NULL | – | – | new column |
| `work_status_change` | `org_id`, `wg_id` | columns | `uuid` | NOT NULL | – | – | new column |
| `work_status_change` | `topic_id` | column | `uuid` | NULL | – | – | new column |
| `work_status_change` | `at` | column | `timestamptz` | NOT NULL | – | – | new column |
| `work_status_change` | `kind` | column | `text`, CHECK in (`created`, `moved`, `topic`) | NOT NULL | – | – | new column |
| `work_status_change` | `from_status_id`, `to_status_id` | columns | `uuid` | NULL | – | – | new column |
| `work_status_change` | `from_category` | column | `text`, CHECK in the three categories | NULL | – | – | new column |
| `work_status_change` | `to_category` | column | `text`, CHECK in the three categories | NOT NULL | – | – | new column |
| `work_status_change` | `work_status_topic` (`topic_id`, `at`), `work_status_org` (`org_id`, `at`) | indexes | – | – | – | – | new index |
| `work_sprint_change` [P] | – | table | – | – | – | – | new table, filled from the audit rows by the rebuilder |
| `work_sprint_change` | `audit_seq` | column, PK part | `bigint` | NOT NULL | – | `audit(seq)` | new column |
| `work_sprint_change` | `task_id` | column, PK part | `uuid` | NOT NULL | – | – | new column |
| `work_sprint_change` | `kind` | column, PK part | `text`, CHECK in (`added`, `removed`, `completed`, `reopened`, `estimate`) | NOT NULL | – | – | new column |
| `work_sprint_change` | `sprint_id` | column | `uuid` | NOT NULL | – | `sprint(id)` | new column |
| `work_sprint_change` | `org_id`, `wg_id` | columns | `uuid` | NOT NULL | – | – | new column |
| `work_sprint_change` | `at` | column | `timestamptz` | NOT NULL | – | – | new column |
| `work_sprint_change` | `points_delta` | column | `numeric(6,1)` | NULL | – | – | new column |
| `work_sprint_change` | `seconds_delta` | column | `integer` | NULL | – | – | new column |
| `work_sprint_change` | `work_sprint_at` (`sprint_id`, `at`) | index | – | – | – | – | new index |

Storage: `projection` – `work_status_change`, `work_sprint_change` (rebuilt from `audit` by `agent-hub
rebuild-projections`; written with every audit row whatever the feature switch says).

### WM-14

| Table | Object | Kind | Type | NULL | Default | Foreign key | Change |
|---|---|---|---|---|---|---|---|
| `automation_rule` | – | table | – | – | – | – | new table |
| `automation_rule` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `automation_rule` | `org_id` | column | `uuid` | NOT NULL | – | – | new column |
| `automation_rule` | `topic_id` | column | `uuid` | NULL | – | – | new column |
| `automation_rule` | `trigger` | column | `text`, CHECK in the trigger catalog | NOT NULL | – | – | new column |
| `automation_rule` | `trigger_params` | column | `jsonb` (codes and IDs) | NOT NULL | `'{}'` | – | new column |
| `automation_rule` | `conditions` | column | `jsonb` (an array) | NOT NULL | `'[]'` | – | new column |
| `automation_rule` | `actions` | column | `jsonb` (an array) | NOT NULL | – | – | new column |
| `automation_rule` | `enabled` | column | `boolean` | NOT NULL | `true` | – | new column |
| `automation_rule` | `version` | column | `integer` | NOT NULL | `1` | – | new column |
| `automation_rule` | `created_by`, `updated_by` | columns | `uuid` | NOT NULL | – | – | new column |
| `automation_rule` | `created_at`, `updated_at` | columns | `timestamptz` | NOT NULL | – | – | new column |
| `automation_rule` | `archived_at` | column | `timestamptz` | NULL | – | – | new column |
| `automation_rule` | `automation_rule_live` (`org_id`, `trigger`) WHERE `enabled` AND `archived_at` IS NULL | index | – | – | – | – | new index |
| `automation_rule` | `automation_rule_history` | trigger (`hub.keep_row()`) | – | – | – | – | new trigger |
| `automation_event` | – | table | – | – | – | – | new table |
| `automation_event` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `automation_event` | `org_id` | column | `uuid` | NOT NULL | – | – | new column |
| `automation_event` | `topic_id`, `task_id`, `sprint_id`, `cause_run_id` | columns | `uuid` | NULL | – | – | new column |
| `automation_event` | `trigger` | column | `text`, CHECK in the trigger catalog | NOT NULL | – | – | new column |
| `automation_event` | `payload` | column | `jsonb` (codes and IDs) | NOT NULL | `'{}'` | – | new column |
| `automation_event` | `depth` | column | `smallint`, CHECK 0–6 | NOT NULL | `0` | – | new column |
| `automation_event` | `created_at` | column | `timestamptz` | NOT NULL | – | – | new column |
| `automation_event` | `processed_at` | column | `timestamptz` | NULL | – | – | new column |
| `automation_event` | `automation_event_open` (`org_id`, `created_at`, `id`) WHERE `processed_at` IS NULL | index | – | – | – | – | new index |
| `automation_run` [AO] | – | table | – | – | – | – | new table, append-only (`hub.refuse_change()`) |
| `automation_run` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `automation_run` | `rule_id` | column | `uuid` | NOT NULL | – | `automation_rule(id)` | new column |
| `automation_run` | `rule_version` | column | `integer` | NOT NULL | – | – | new column |
| `automation_run` | `org_id` | column | `uuid` | NOT NULL | – | – | new column |
| `automation_run` | `task_id`, `cause_run_id` | columns | `uuid` | NULL | – | – | new column |
| `automation_run` | `event_id` | column | `uuid` | NOT NULL | – | `automation_event(id)` | new column |
| `automation_run` | `trigger` | column | `text` | NOT NULL | – | – | new column |
| `automation_run` | `at` | column | `timestamptz` | NOT NULL | – | – | new column |
| `automation_run` | `result` | column | `text`, CHECK in (`done`, `no_match`, `not_permitted`, `failed`, `loop_stopped`, `throttled`) | NOT NULL | – | – | new column |
| `automation_run` | `error_code` | column | `text` | NULL | – | – | new column |
| `automation_run` | `actions` | column | `jsonb` (per action: code, target IDs, outcome code) | NOT NULL | `'[]'` | – | new column |
| `automation_run` | `depth` | column | `smallint` | NOT NULL | – | – | new column |
| `automation_run` | `automation_run_rule` (`rule_id`, `at` DESC, `id` DESC), `automation_run_task` (`task_id`, `at` DESC, `id` DESC) | indexes | – | – | – | – | new index |
| `task_offer` | – | table | – | – | – | – | new table |
| `task_offer` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `task_offer` | `org_id` | column | `uuid` | NOT NULL | – | – | new column |
| `task_offer` | `task_id` | column | `uuid` | NOT NULL | – | `task(id)` | new column |
| `task_offer` | `rule_id` | column | `uuid` | NOT NULL | – | `automation_rule(id)` | new column |
| `task_offer` | `run_id` | column | `uuid` | NOT NULL | – | `automation_run(id)` | new column |
| `task_offer` | `offered_at` | column | `timestamptz` | NOT NULL | – | – | new column |
| `task_offer` | `answered_at` | column | `timestamptz` | NULL | – | – | new column |
| `task_offer` | `answer` | column | `text`, CHECK in (`started`, `dismissed`) | NULL | – | – | new column |
| `task_offer` | `answered_by` | column | `uuid` | NULL | – | – | new column |
| `task_offer` | `task_offer_open` (`task_id`) WHERE `answered_at` IS NULL | unique index | – | – | – | – | new index |
| `audit` | `actor_kind` CHECK gains `automation` | check constraint | – | – | – | – | changed constraint |

Storage: `HISTORY` – `automation_rule`; `kept` – `automation_event` (`processed_at` set once) and `task_offer`
(`answered_at`, `answer`, `answered_by` set once, together); append-only – `automation_run`.

### WM-16a

| Table | Object | Kind | Type | NULL | Default | Foreign key | Change |
|---|---|---|---|---|---|---|---|
| `task_watcher` | – | table | – | – | – | – | new table |
| `task_watcher` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `task_watcher` | `org_id`, `user_id` | columns | `uuid` | NOT NULL | – | – | new column |
| `task_watcher` | `task_id` | column | `uuid` | NOT NULL | – | `task(id)` | new column |
| `task_watcher` | `since` | column | `timestamptz` | NOT NULL | – | – | new column |
| `task_watcher` | `source` | column | `text`, CHECK in (`manual`, `creator`, `assignee`, `mention`, `rule`) | NOT NULL | – | – | new column |
| `task_watcher` | `ended_at` | column | `timestamptz` | NULL | – | – | new column |
| `task_watcher` | `ended_by` | column | `uuid` | NULL | – | – | new column |
| `task_watcher` | `task_watcher_open` (`task_id`, `user_id`) WHERE `ended_at` IS NULL | unique index | – | – | – | – | new index |
| `task_watcher` | `task_watcher_user` (`user_id`, `since` DESC) WHERE `ended_at` IS NULL | index | – | – | – | – | new index |
| `task_mention` | – | table | – | – | – | – | new table |
| `task_mention` | `id` | column, PK | `uuid` | NOT NULL | `gen_random_uuid()` | – | new column |
| `task_mention` | `org_id`, `event_id`, `user_id`, `by_id` | columns | `uuid` | NOT NULL | – | – | new column |
| `task_mention` | `task_id` | column | `uuid` | NOT NULL | – | `task(id)` | new column |
| `task_mention` | `at` | column | `timestamptz` | NOT NULL | – | – | new column |
| `task_mention` | `task_mention_one` (`event_id`, `user_id`) | unique index | – | – | – | – | new index |
| `user_settings` | `work_notifications` | column | `jsonb` (kind code → boolean; a missing kind is on) | NOT NULL | `'{}'` | – | new column |
| `notification` | `kind` CHECK gains `task.assigned`, `task.status`, `task.changed`, `task.mentioned`, `task.due`, `task.agent_offer`, `automation.notice`, `sprint.state` | check constraint | – | – | – | – | changed constraint |

Storage: `kept` – `task_watcher` (`ended_at`, `ended_by` set once, together; watching again adds a row, as
`task_pin`); append-only – `task_mention` (`hub.refuse_change()`).

### WM-16b

| Table | Object | Kind | Type | NULL | Default | Foreign key | Change |
|---|---|---|---|---|---|---|---|
| `work_log` | – | table | – | – | – | – | new table |
| `work_log` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `work_log` | `org_id`, `wg_id`, `user_id`, `created_by` | columns | `uuid` | NOT NULL | – | – | new column |
| `work_log` | `task_id` | column | `uuid` | NOT NULL | – | `task(id)` | new column |
| `work_log` | `started_at`, `created_at` | columns | `timestamptz` | NOT NULL | – | – | new column |
| `work_log` | `seconds` | column | `integer`, CHECK 60–604800 | NOT NULL | – | – | new column |
| `work_log` | `voided_at` | column | `timestamptz` | NULL | – | – | new column |
| `work_log` | `voided_by` | column | `uuid` | NULL | – | – | new column |
| `work_log` | `replaces_id` | column | `uuid` | NULL | – | `work_log(id)` | new column |
| `work_log` | `work_log_task` (`task_id`, `started_at` DESC, `id` DESC) | index | – | – | – | – | new index |
| `task` | `estimate_seconds` | column | `integer`, CHECK ≥ 0 | NULL | – | – | new column |
| `task` | `remaining_seconds` | column | `integer`, CHECK ≥ 0 | NULL | – | – | new column |

Storage: `kept` – `work_log` (`voided_at`, `voided_by` set once, together; an edit voids the row and adds one).

### WM-23

| Table | Object | Kind | Type | NULL | Default | Foreign key | Change |
|---|---|---|---|---|---|---|---|
| `user_settings` | `shortcuts` | column | `boolean` | NOT NULL | `true` | – | new column |

WM-01, WM-06, WM-08, WM-10, WM-11, WM-13, WM-15, WM-17 … WM-22 and WM-24 … WM-26 change no table.

## 5. Parallel work known when this list was written (2026-12-10)

- Pull request #898 ("Web frontend shows exactly what the database holds") and #896 (the hourly token chart) change
  the web client broadly; WM-04 (theme) and WM-18 (navigation) look at them first.
- The calm-pages package WP-1 converts `/o/:org`, `/o/:org/tasks` and `/o/:org/w/:wg`
  ([calm-pages-work-packages.md](calm-pages-work-packages.md)); WM-11, WM-23 and WM-25 change the same dashboard and
  follow whichever state is on `develop`, never adding an allow-list entry.
- The inventory of client-side calculations ([frontend-logic-inventory.md](frontend-logic-inventory.md), rule E-58)
  moves figures to the hub; no package of this list adds a calculation to a client.
