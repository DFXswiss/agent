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
   in DEV and for local hubs, off in STG and production. A package tests both states: its function switched on, and
   switched off the `404`, the refused new fields and the unchanged old behaviour.
3. **Contracts are additive** (ADR-027 §3): a separate commit with fixtures (valid and invalid) and the note
   `contracts/changes/<package id>.md`. An older client and an older hub stay green (ADR-906, "Additive contracts").
4. **Migrations** follow ADR-504: created with `python scripts/new_migration.py hub <name> --purpose "<one line>"`,
   named by their full stem, `-- requires: <stem>` where one builds on another, never a change of a migration on
   `develop`. A migration contains no `DELETE`, `TRUNCATE` or `DROP` of a table or column that holds data (E-66).
   Every new column is classified in `e2e/platform/checks/hub_columns.py` (ADR-046) and every new table in
   `agent_hub.storage.history` and `agent_hub.backup.tables` in the same change; a table whose rows are updated gets
   its `<table>_history` trigger.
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
9. **Design acceptance of a web package.** The pull request attaches screenshots of every new screen and dialog in
   light and dark, at 1470 × 923 and at 390 × 844, with the empty state, a filled state and an error state, taken by
   its end-to-end tests (`web/e2e/work/screens/`, stored as CI artefacts, never in the repository). The reviewers
   check them against ADR-906 §10 and the design section of E-74: structure familiar to a Jira user, no Atlassian
   name, logo, icon or font, consistent spacing and type, contrast, focus, the phone layout.
10. **Specification.** A package turns the "planned" marks of the sections it builds into the built state (the
    heading keeps `ADR-906`, the mark names the package as built) and updates the old statements its change touches
    (REVIEW.md, "A changed rule, an old text").

## 2. The packages

"Hub" stands for hub, contracts and agent tool in one pull request; "Web" for the web client.

| ID | Title | ADR-906 | Kind | Depends on |
|---|---|---|---|---|
| WM-01 | Feature switch and extension points | §11 | Hub, Web | – |
| WM-02 | Workflows, statuses, transitions, resolution | §1 | Hub | WM-01 |
| WM-03 | Issue types, hierarchy, keys per topic | §2 | Hub | WM-01 |
| WM-04 | Theme: light and dark for the whole client, semantic tokens | §10.6 | Web (one hub setting) | WM-01 |
| WM-05 | Rank and boards | §3 | Hub | WM-02 |
| WM-06 | Work kit of the web client: lozenge, icons, avatar, card, drag and drop | §10.6, §10.7, §3.8 | Web | WM-04 |
| WM-07 | Sprints, backlog, story points | §4 | Hub | WM-05 |
| WM-08 | Task page: two columns, status button, type, parent, children, keys | §1, §2, §10.5 | Web | WM-02, WM-03, WM-06 |
| WM-09 | Start and due date, timeline data | §5 | Hub | WM-03 |
| WM-10 | Query language: grammar, vectors, search and count at the hub, agent tool | §6 | Hub | WM-02, WM-03, WM-05, WM-07, WM-09, WM-16 |
| WM-11 | Query language in the web client, saved filters | §6 | Web | WM-10 |
| WM-12 | Report projections and report routes | §7.1, §7.2 | Hub | WM-02, WM-07 |
| WM-13 | Reports in the web client | §7.2, §10.11 | Web | WM-12, WM-18 |
| WM-14 | Automation rules, runs, offers | §8 | Hub | WM-02, WM-10, WM-16 |
| WM-15 | Automation in the web client: rule dialog, runs, the offer on the task | §8, §10.11 | Web | WM-14, WM-19 |
| WM-16 | Watchers, notifications, mentions, time logging, estimates | §9 | Hub | WM-01 |
| WM-17 | Watchers, notifications, mentions and time tracking in the web client | §9 | Web | WM-16, WM-08 |
| WM-18 | Navigation: projects, the project's views, header search and "Create" | §10.1–§10.4 | Web | WM-03, WM-06 |
| WM-19 | Project settings and the workflow editor | §1, §2, §3, §10.1 | Web | WM-02, WM-03, WM-05, WM-18 |
| WM-20 | Status board | §3, §10.11 | Web | WM-05, WM-08, WM-18 |
| WM-21 | Backlog and sprints | §4, §10.11 | Web | WM-07, WM-20 |
| WM-22 | Timeline | §5, §10.11 | Web | WM-09, WM-18 |
| WM-23 | Keyboard shortcuts, command palette, bulk edit | §10.8–§10.10 | Web (one hub route, one setting) | WM-08, WM-18 |
| WM-24 | Dashboards and gadgets | §7.3 | Web, agent tool | WM-11, WM-13 |
| WM-25 | Tickets keep working: table columns, grouping, history and import for the new fields | §1–§5, §9 | Web, agent tool | WM-03, WM-07, WM-09, WM-16 |
| WM-26 | Acceptance: the eight flows end to end, screenshots, the specification marked built | all | E2E | all |

Switching the feature on in STG and then in production is not a package: each is a one-line change of
`src/agent_hub/features.json` in a pull request of its own, after WM-26 (ADR-906 §11 item 5).

### Parallel groups

A package starts when everything it depends on is merged. The waves below are the earliest start; the packages of one
wave run in parallel.

| Wave | Packages |
|---|---|
| 1 | WM-01 |
| 2 | WM-02, WM-03, WM-04, WM-16 |
| 3 | WM-05, WM-06, WM-09 |
| 4 | WM-07, WM-08, WM-18 |
| 5 | WM-10, WM-12, WM-17, WM-19, WM-20, WM-22, WM-23, WM-25 |
| 6 | WM-11, WM-13, WM-14, WM-21 |
| 7 | WM-15, WM-24 |
| 8 | WM-26 |

Shared files and how the parallel packages avoid each other:

- **The task fields.** WM-01 turns the field handling of `src/agent_hub/tasks/fields.py` into a discovered extension
  point (`<area>/task_fields.py:FIELDS`, ADR-027 §4: files are added, lists are never edited), with today's four
  fields as its first entries and unchanged behaviour. WM-02, WM-03, WM-05, WM-07, WM-09 and WM-16 each add a file.
- **`task_row`** (`contracts/api/objects.json`) and the fields request gain properties in six packages. Each adds its
  own properties in its own commit; a conflict there is merged, never rebased over (`CONTRIBUTING.md`).
- **`PUT /v1/me/settings`** gains `theme` (WM-04), `work_notifications` (WM-16) and `shortcuts` (WM-23).
- **The notification kinds**: WM-16 adds every kind of ADR-906 (§8 and §9) to the check constraint at once, so WM-14
  changes no constraint.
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

- **Scope:** ADR-906 §1 completely: tables, the trigger `task_status_sync`, the workflow routes, the transition
  routes, the conditions that need only existing data (`assignee_required`, `resolution_required`, `actor_in`,
  `blockers_completed`, `no_agent_working`; the conditions over children, points and dates are registered by WM-03,
  WM-07 and WM-09 with their columns), the compatible fields route, the hub's own status changes, the job
  `work.workflow_change`, the kind `workflow.profile`, audit, the commands `workflow …`, `topic workflow set`, `task
  transition(s)`.
- **Areas:** `src/agent_hub/work/workflows/`, `src/agent_hub/tasks/` (a field file, the status paths of close, reopen
  and first prompt), `src/agent_hub/db/migrations/`, `contracts/`, `src/agent_platform/workflows.py`.
- **Tests:** hub (every rule of §1 items 1–13, both writers of `status`, the trigger against the previous release's
  statements, archive with and without `move_to`, the bounds, the change job with a restart in the middle, an old
  client's requests unchanged); contract; agent tool.

### WM-03 – Issue types, hierarchy, keys per topic

- **Scope:** ADR-906 §2: type columns and tables, parent and its level rules, `children` with progress, the epic
  colour, the key counter and `task_key` with the backfill, key resolution, adoption, the kinds `type.profile` and
  `topic.work`, the condition `children_completed`, the commands.
- **Areas:** `src/agent_hub/work/types/`, `src/agent_hub/work/keys/`, a task field file, migrations, `contracts/`,
  `src/agent_platform/issuetypes.py`, `topickeys.py`, the `--task` resolver of the agent tool (keys and `#number`).
- **Tests:** hub (levels in every combination, a type change with children, the 500 bound, the counter under
  concurrent creations, a move between topics, old keys resolving, adoption with taken numbers, unreadable parents);
  contract; agent tool (dry run and apply of `topic key adopt`, `--task KEY-1` everywhere).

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

- **Scope:** ADR-906 §3 at the hub: `task.rank` with its backfill and the rank module, `POST /v1/tasks/rank`,
  `order=rank`, boards, columns and the status map, the computed default board, the board view and the column pages,
  swimlane keys, `over_limit`, the transition with a rank in one transaction, the kind `board.profile`, the commands.
- **Areas:** `src/agent_hub/work/rank/`, `src/agent_hub/work/boards/`, a task field file, migrations, `contracts/`
  (with `vectors/rank.json`), `src/agent_platform/boards.py`.
- **Tests:** hub (midpoints and the spread against the vectors, concurrent moves, 100 tasks, the default board of the
  default and of an own workflow, a status in no column, the completed window, lanes, readable workgroups only);
  contract; agent tool.

### WM-06 – Work kit of the web client

- **Scope:** `web/src/ui/work/`: `Lozenge` (extends the calm `StateLabel`), `TypeIcon`, `PriorityIcon`, `Avatar`,
  `KeyLink`, `Card`, `Progress`, the icon data with the licence note, the drag-and-drop layer (pointer, touch and
  keyboard, live announcements, reduced motion) over `@dnd-kit` with its decision note; a kit page for the
  screenshots.
- **Tests:** web unit (every component and state, the keyboard drag); end-to-end (the kit page in both themes and
  sizes, axe).

### WM-07 – Sprints, backlog, story points

- **Scope:** ADR-906 §4 at the hub: sprints and their routes, `task.sprint_id` and `task.points`, start and complete
  with the move of open tasks, the backlog answer and its pages, kanban `backlog_split`, the kind `sprint.profile`,
  the condition `points_required`, the commands.
- **Areas:** `src/agent_hub/work/sprints/`, a task field file, migrations, `contracts/`,
  `src/agent_platform/sprints.py`.
- **Tests:** hub (one active sprint under concurrent starts, complete into the backlog and into a sprint, sub-tasks
  follow their parent, bounds, a closed sprint refuses changes); contract; agent tool.

### WM-08 – Task page

- **Scope:** ADR-906 §10 item 5 and the web parts of §1 and §2: the two-column Details tab, the status button with
  the hub's transitions and refusals, the resolution dialog, type, parent picker, children with progress, the epic
  badge, keys in the title, the rows, the links and the browser tab, the key links in chat and whiteboard texts.
- **Areas:** `web/src/ui/screens/task/`, `web/src/core/work/`, `web/src/ui/task-tabs/chat/` (key links),
  06-web.md §5.2b.
- **Tests:** web unit; end-to-end desktop and phone (a custom workflow walked on the task page, a refused transition,
  a sub-task created under a story, an epic's progress); the inventory of every piece of information and control the
  Details tab had and where it is afterwards.

### WM-09 – Start and due date, timeline data

- **Scope:** ADR-906 §5 at the hub: the two columns, filters and `order=due`, the timeline route with spans and late
  links, the condition `due_date_required`, the commands.
- **Tests:** hub (the date check, spans from children, late links, the window bound); contract; agent tool.

### WM-10 – Query language at the hub and in the agent tool

- **Scope:** ADR-906 §6: `contracts/query/` (grammar, fields, errors), `contracts/vectors/query.json`, the Python
  parser, resolver, splitter and completion (`src/agent_platform/query/`), the hub's search and count routes with the
  compiler (`src/agent_hub/work/search/`), `list_tasks` with `query`, the kind `filter.profile`, the commands `task
  search` and `task filter …`.
- **Tests:** contract (every vector parses in Python; the grammar file and the fields file agree with the parser's
  tables); hub (every field and operator against real rows, every function, the bounds, the statement timeout,
  readable workgroups only, an injection attempt in every value position); agent tool (split and bounded scan,
  saved filters).

### WM-11 – Query language in the web client

- **Scope:** the TypeScript parser, resolver, splitter and completion (`web/src/core/query/`) against the same
  vectors; the switch "Filters | Query" of the dashboard, the query field with completion and inline errors, "Show as
  query", saved filters in the views menu, the query in the fragment.
- **Tests:** web unit (every vector; completion at every cursor case); end-to-end desktop and phone (a query with a
  hub part and a sealed part, the count of searched tasks, a saved shared filter on a second account).

### WM-12 – Report projections and routes

- **Scope:** ADR-906 §7 items 1 and 2: the two projections written with the audit rows, their rebuilders (also over
  the rows from before the package), the five report routes, the commands `report …` and `sprint health`.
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
  hub's signals), the actions, loop protection, the hub's disabling of a failing rule, the actor kind `automation`,
  the kind `automation.profile`, the commands.
- **Tests:** hub (every trigger, condition and action; the three template rules end to end at the hub; depth, the
  same-rule guard, both throttles, the 20 failures; a rule on tasks of a workgroup its author cannot read; an offer
  ended by a start; the job after a restart with open events); contract; agent tool.

### WM-15 – Automation in the web client

- **Scope:** `…/settings/automation` (ten rules, the rule dialog trigger → condition → action with the templates),
  `…/settings/automation/runs`, the runs of a task in its history, the offer on the task page and in the
  notification.
- **Tests:** web unit; end-to-end desktop and phone (a template rule set up and seen running; an offer accepted).

### WM-16 – Watchers, notifications, mentions, time logging, estimates at the hub

- **Scope:** ADR-906 §9: the tables, the routes, automatic watching, every notification kind of §8 and §9 with the
  coalescing rule and the daily job `work.due`, the preferences, the kind `task.worklog`, `time` on the task row, the
  commands.
- **Tests:** hub (who is notified of what and who is not, the acting person, an unread one coalesced, preferences,
  a mention of a non-reader, a voided and replaced log, each `adjust`, sums on a parent); contract; agent tool.

### WM-17 – Watchers, notifications, mentions and time tracking in the web client

- **Scope:** the watch control and the watcher list, the sentences of the new notification kinds, the preferences in
  "Preferences", the mention picker in the chat composer and the whiteboard, "Log work" and the time-tracking block of
  the detail column.
- **Tests:** web unit; end-to-end desktop and phone (a mention notifies a second account; work logged and the
  remaining estimate lowered).

### WM-18 – Navigation, projects, search and "Create"

- **Scope:** ADR-906 §10 items 1–4: `/o/:org/projects` and `…/all`, the redirect `/o/:org/p/:topic`, the third level
  in the sidebar and the page bar, the header search (key jump, title search, query) and "Create" with the extended
  capture form as dialog and sheet, the label "Situations" for the dashboard's board mode, the routing table, the
  one-place check.
- **Tests:** web unit; end-to-end desktop and phone (create an epic, a story below it and a sub-task from three
  different pages; jump to a key).

### WM-19 – Project settings and the workflow editor

- **Scope:** `…/settings` (key, workflow in use, link to the fields dialog), `…/settings/types`, `…/settings/board`
  (columns, status map, limits, swimlane, estimate, mode, quick filters), `/o/:org/workflows` and
  `/o/:org/workflows/:workflow` (statuses by category, transitions as a table with conditions, resolutions, archive
  with `move_to`), the dialog that assigns a workflow with its mapping.
- **Tests:** web unit; end-to-end desktop and phone (a workflow with a fourth status and a condition built, assigned
  with a mapping, a board column mapped to it).

### WM-20 – Status board

- **Scope:** ADR-906 §3 in the web client: `…/board` (summary, columns with ten cards, "Show all", swimlanes as
  disclosures, WIP marks, quick filters, the board switch), `…/board/:column`, drag between columns with dimmed
  targets and drop zones per status, reorder, the keyboard drag and "Move to …", the phone layout with one column.
- **Tests:** web unit; end-to-end desktop and phone (cards moved through a custom workflow by pointer, by keyboard
  and by the menu; a refused drop; a column over its limit; the volume suite's calm check with 500 cards).

### WM-21 – Backlog and sprints

- **Scope:** `…/backlog` and `…/backlog/all`: ranking by drag, creating, editing, starting and completing a sprint
  with the dialogs (goal, dates, where open tasks go), points on the rows and their sums, the sprint switch of the
  board.
- **Tests:** web unit; end-to-end desktop and phone (plan a sprint from the backlog, start it, complete it with open
  tasks).

### WM-22 – Timeline

- **Scope:** `…/timeline` and `…/timeline/all`: epics with their children, bars from the hub's spans, dependency
  arrows with the late mark, drag and keyboard editing of dates, zoom and paging of the window.
- **Tests:** web unit; end-to-end desktop and phone (epics seen on the timeline, a bar moved, a late dependency
  marked; no sideways scroll of the document).

### WM-23 – Keyboard shortcuts, command palette, bulk edit

- **Scope:** ADR-906 §10 items 8–10: the shortcut registry and its help, the setting `shortcuts`, the command
  palette, `POST /v1/tasks/bulk` with its command `task bulk`, the checkboxes and the bulk bar of the table and the
  backlog list.
- **Tests:** hub (bulk: per-task results, a refusal of one task, 100 tasks, a hub failure fails the call); web unit;
  end-to-end (each shortcut, none while typing, switched off; a bulk transition of ten tasks); agent tool.

### WM-24 – Dashboards and gadgets

- **Scope:** ADR-906 §7 item 3: the kind `dashboard.profile`, `/o/:org/dashboards` and one dashboard with its six
  gadget types, add, configure, reorder and remove a gadget, share; the commands `dashboard …`.
- **Tests:** contract; web unit; end-to-end desktop and phone (a dashboard with the four gadgets of the order);
  agent tool.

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
| `workflow_change` | `moved` | column | `integer` | NOT NULL | `0` | – | new column |
| `workflow_change` | `done_at` | column | `timestamptz` | NULL | – | – | new column |
| `task` | `status_id` | column | `uuid` | NULL | – | `workflow_status(id)` | new column |
| `task` | `resolution_id` | column | `uuid` | NULL | – | `workflow_resolution(id)` | new column |
| `task` | `status_at` | column | `timestamptz` | NOT NULL | – (set by the hub and the trigger) | – | new column, backfill: `closed_at` of a closed task, else `created_at` |
| `task` | `task_status_id` (`wg_id`, `status_id`, `last_activity_at` DESC, `id` DESC) WHERE `status_id` IS NOT NULL | index | – | – | – | – | new index |
| `task` | `task_status_sync` BEFORE INSERT OR UPDATE | trigger | – | – | – | – | new trigger |
| `workflow_status`, `workflow_transition`, `workflow_resolution`, `topic_workflow` | `<table>_history` | trigger (`hub.keep_row()`) | – | – | – | – | new trigger |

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
| `task_key` | `current` | column | `boolean` | NOT NULL | – | – | new column |
| `task_key` | `task_key_current` (`task_id`) WHERE `current` | unique index | – | – | – | – | new index |
| `task_key`, `topic_key_counter` | rows for every existing task with a topic, numbered per topic by `created_at`, `id` | rows | – | – | – | – | backfill |
| `task` | `issue_type` | column | `text`, CHECK in (`epic`, `story`, `task`, `bug`, `subtask`, `custom`) | NOT NULL | `'task'` | – | new column |
| `task` | `type_id` | column | `uuid` | NULL | – | `issue_type(id)` | new column |
| `task` | `parent_id` | column | `uuid` | NULL | – | `task(id)` | new column |
| `task` | `color` | column | `text`, CHECK in the eight colour names | NULL | – | – | new column |
| `task` | `task_type_custom`: (`issue_type` = `'custom'`) = (`type_id` IS NOT NULL) | check constraint | – | – | – | – | new constraint |
| `task` | `task_parent` (`parent_id`) WHERE `parent_id` IS NOT NULL | index | – | – | – | – | new index |
| `task` | `task_issue_type` (`wg_id`, `issue_type`, `last_activity_at` DESC, `id` DESC) | index | – | – | – | – | new index |
| `issue_type`, `topic_type`, `task_key` | `<table>_history` | trigger (`hub.keep_row()`) | – | – | – | – | new trigger |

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

`task.rank` is of the class `cursor` in `agent_hub.storage.history` (not watched by `task_history`): a spread of ranks
changes no order; a person's move is the audit row `task.rank`.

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
| `automation_run` | `result` | column | `text`, CHECK in (`done`, `no_match`, `failed`, `loop_stopped`, `throttled`) | NOT NULL | – | – | new column |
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

### WM-16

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
| `user_settings` | `work_notifications` | column | `jsonb` (kind code → boolean; a missing kind is on) | NOT NULL | `'{}'` | – | new column |
| `notification` | `kind` CHECK gains `task.assigned`, `task.status`, `task.changed`, `task.mentioned`, `task.due`, `task.agent_offer`, `automation.notice`, `sprint.state` | check constraint | – | – | – | – | changed constraint |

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
