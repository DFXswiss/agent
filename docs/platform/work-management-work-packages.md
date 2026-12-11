# Work management: the work packages WM-01 … WM-26

Rule [E-76](KONZEPT.md#e-76), design [ADR-906](adr/906-work-management.md). This document lists the packages that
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
   and the user interface (the gated jobs are `work.automation` and `work.due`); it does not gate what the hub
   maintains: ranks, `status_at` and the report projections
   are kept for every task in every environment from their migration on, so switching on needs no data step, and
   it never switches integrity off (ADR-906 §11 item 2: the transition checks and the pending-change refusal of a
   topic with an own workflow, the job `work.workflow_change`, the triggers of §2 item 9, closed ⇔ `completed`).
   What is part of the feature is not written while it is off: no watcher row (also not automatically), no
   automation event, no notification of a new kind. A
   package tests both states: its function switched on, and switched off the `404`, the refused new fields and
   parameters, the unchanged old behaviour, and that what the hub maintains is still maintained.

   **Rights (rule 2a).** A package changes a task only with `task:write` on it; an act over several tasks changes
   those the caller may write and answers as `left` the number of tasks the caller reads but may not write; no
   list, count (`left`, `moved`, `to_backlog` included), figure, run list or notification names or counts a task of
   a workgroup the caller or recipient does not read. A request that names a task the caller cannot read is answered
   like one that names an unknown task. The design is narrowed so that this needs no special case (ADR-906,
   Context, rule 3): **a tree lives in one workgroup** (whoever reads a task reads its parent, epic and children),
   **configuration never depends on which tasks exist** (an archived status always names `move_to`, a workflow
   change maps every live non-default status, a default status never changes) and **a rule names no task**. The
   only things a caller can learn about a task they do not read are the three recorded exceptions – a bare fact
   each: (1) a bound over a sprint or a rule (`413 quota_exceeded` at 1 000 tasks, the `to_backlog` of a full
   target sprint, a throttled or disabled rule; WM-07, WM-14); (2) the running number of a key (WM-03); (3) the
   rank, one order over all tasks of the organization, whose gaps, length and spreads depend on tasks the caller
   may not read (WM-05). A package
   adds no further one: a new case is a change of ADR-906 first (test WM-HUB-rights).

   **Every writer (rule 2c).** A value that must stay in step with another – `status_id`, `resolution_id` and
   `status_at` with `status` and `topic_id`; a task's key, its sub-tasks' topic and its sprint with `topic_id`; a
   tree with `wg_id`; the rank of a new task – is kept by a trigger, so that it holds for every writer, also the hub
   of the previous release on the new schema (ADR-906 §1 item 4, §2 items 3 and 9, §3 item 1; test
   WM-HUB-writers). A trigger only repairs or refuses the row as it would be stored; it never depends on which
   columns a statement set. A package that adds such a value names every writer in its pull request, and every
   task column its triggers and configuration writes can change stands in the table "Every change of a task
   column, by its cause" of ADR-906 (Context) with the row that records it.

   **Request fields (rule 2d).** For every NOT NULL column of a new table the package's contract says which
   request field or which rule of the hub gives its value at creation and whether it can change (ADR-906 and
   03-api.md §4.18 name them: IDs in paths and bodies are client-chosen UUIDv7; `board.topic_id`,
   `sprint.board_id`, `automation_rule.topic_id`, a status's category and `category_default`, a transition's ends
   and an own type's level are set once).

   **Reuse (rule 2b).** A package adds no route that writes a field of a task, lists tasks or counts them: it extends `PUT
   /v1/tasks/{task}/fields`, `GET /v1/workgroups/{wg}/tasks`, `GET /v1/orgs/{org}/tasks/counts` and `GET
   /v1/me/tasks/counts`. Every other new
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
   **What a new page, list, header item or settings section also needs** – each web package does it for what it
   adds, and its areas name the files:
   - **the hub's list of web routes:** every new page and sub-page is entered in `SPA_ROUTES` of
     `src/agent_hub/static_routes.py` (ADR-642 §5, ADR-796 §5), with the count in
     `tests/platform/hub/core/test_static_headers.py`; `test_spa_routes_are_the_routes_of_the_web_client` fails
     for a web route the hub does not list. Without the entry a reload of the address is answered by the
     catch-all `not_found_page`, the page with the status `404`. So a package of kind "Web" changes this one hub
     file and its test, and nothing else of the hub. **A page route of the feature is listed whatever the switch
     says:** `SPA_ROUTES` is static, the hub answers it `200` like every other page route, and with the switch
     off the web client shows its not-found page (`WORK_ROUTE`, as #914 built it);
   - **the volume suite's coverage** (ADR-086 §4, 06-web.md §12.4): every new list gets its ID in the closed set
     `web/src/core/lists/ids.ts`, and a volume spec names in its `COVERS` every new list ID, every new page as
     its `route:<pattern>` entry, every new header item (the search, "Create") and every new settings section
     (theme, shortcuts, the notification switches);
   - **every full-list sub-page uses the shared full-list shell** (`FullListPage`) with its search and its sort
     (C4, 06-web.md §12.3c); a full list without a search or a sort is a defect (REVIEW.md, "Calm pages"). **The
     order, one rule** (ADR-906 §10 item 11, in the form of ADR-455 §5): the default order of a full list is the
     hub order of its route as 03-api.md §4.18 states it in the row of that route (a list without a hub route –
     the dashboards, the saved filters – takes the client's order ADR-906 §10
     item 11 names). A paged full list shows the pages it has loaded and loads the next with "Load more"
     (06-web.md §12.4), never by itself while a person scrolls. **Sorting:** the one hub sort is the task list's
     existing `order`, which gains values and the parameter `direction` (the one list: the table "The values of `order`" of 03-api.md §4.18); every sort of tasks by a hub value is a request with it, and no other route gains an `order`
     parameter. A client sorts only by a sealed value – a title, a label, a custom field over the scanned tasks;
     the name of an object over a configuration list, whole where the route answers it whole, else over the
     loaded rows with "load all" and their count (ADR-455 §5) –, which is a sealed-only case of the open
     decision D-906-11; a full list of configuration objects offers the hub order and the sort by name, nothing
     else;
   - **the page shows what the database holds** (CONTRIBUTING.md, owner rule of 2026-12-10; ADR-906, Context):
     every number and state a page shows is a field of a hub answer – the size of a paged list is its `total`,
     the size of a list answered whole its number of rows – and the page reads again what it shows when the data
     changes; a client computes none, compares no date with its clock and keeps no reader past a frame of its
     task. A number of a part of a list (live, hidden, archived, planned) is a field of the hub answer too, never
     a count of the client. The only numbers a client forms itself are the sealed-only cases of D-906-11.

   **Areas of each web package for this rule** – beside its screens, every one of them changes
   `src/agent_hub/static_routes.py` and `tests/platform/hub/core/test_static_headers.py` for its pages,
   `web/src/core/lists/ids.ts` for its lists and a volume spec's `COVERS` for its lists, header items and
   settings sections:

   | Package | Pages it enters in `SPA_ROUTES` | Lists, header items and settings sections it enters in the volume coverage |
   |---|---|---|
   | WM-04 | – | the settings section of the theme |
   | WM-11 | – | the saved filters of the views menu |
   | WM-13 | `/o/:org/p/:topic/reports`, `…/reports/:report` | the data table of a report |
   | WM-15 | `/o/:org/p/:topic/settings/automation`, `…/automation/all`, `…/automation/runs`, `…/automation/runs/all`, `/o/:org/automation`, `…/all`, `…/runs`, `…/runs/all` | the rules and the runs |
   | WM-17 | `/o/:org/t/:task/watchers`, `/o/:org/t/:task/worklogs` | the watchers and the work logs; the settings section of the notification switches |
   | WM-18 | `/o/:org/p`, `/o/:org/p/all`, `/o/:org/p/:topic` | the projects; the header items search and "Create" |
   | WM-19 | `/o/:org/p/:topic/settings`, `…/settings/types`, `…/settings/types/all`, `…/settings/boards`, `…/settings/boards/all`, `…/settings/boards/:board`, `/o/:org/workflows`, `…/workflows/all`, `…/workflows/:workflow`, `…/:workflow/statuses`, `…/:workflow/transitions`, `/o/:org/workflows/resolutions`, `/o/:org/issue-types`, `…/issue-types/all` | the types offered, the boards, the columns and quick filters of a board, the workflows, statuses, transitions, resolutions and issue types |
   | WM-20 | `/o/:org/p/:topic/board`, `…/board/:column`, `…/board/lanes` | the cards of a column, the lanes |
   | WM-21 | `/o/:org/p/:topic/backlog`, `…/backlog/all`, `…/backlog/sprints` | the lists of the backlog, the sprints |
   | WM-22 | `/o/:org/p/:topic/timeline`, `…/timeline/all` | the epics and their children |
   | WM-23 | – | the settings section of the shortcuts; the list of the command palette |
   | WM-24 | `/o/:org/dashboards`, `…/dashboards/all`, `/o/:org/dashboards/:dashboard` | the dashboards and the panels of a dashboard |

   WM-08 and WM-25 add no page: they extend the task page and the task overview, whose routes the hub lists
   already, and enter the lists they add (the children of a task; none for WM-25) the same way.
9. **Design acceptance of a web package.** The pull request shows screenshots of every new screen and dialog in
   light and dark, at 1470 × 923 and at 390 × 844, with the empty state, a filled state and an error state. The
   package takes them itself: its own Playwright specs (`web/e2e/work/screens/`, a targeted run of those files
   against a local hub in the package's work VM) write the images, the session brings them into its workspace
   outside the checkout and attaches them to the pull request in a comment (uploaded with the platform browser).
   They are not CI artefacts: no package starts a heavy suite for them (ADR-889), and they are not committed. The
   reviewers check them against ADR-906 §10 and the design section of E-76: structure familiar to a Jira user, no
   Atlassian name, logo, icon or font and not that tracker's pairing of type icons and colours, consistent spacing
   and type, contrast, focus, the phone layout.
10. **Specification.** A package turns the "planned" marks of the sections it builds into the built state (the
    heading keeps `ADR-906`, the mark names the package as built) and updates the old statements its change touches
    (REVIEW.md, "A changed rule, an old text") – among them the tree "with every page" of ADR-642 §2, which each
    package that adds a navigation entry extends with its entry (the status note of ADR-642 names the planned
    entries). The marks exist only once this design (pull request #906) is on
    `develop`. Pull request #914 (WM-01) and #906 may be merged in either order. When a package's pull request is
    merged first, it cannot turn the marks: they are turned by one follow-up pull request of that package's task,
    opened as soon as #906 is merged. When #906 is merged first, the package turns its marks in its own pull
    request, as every later package does. WM-26 checks that none is left.
11. **The audit detail of `task.fields` is a closed contract** (`contracts/audit/task.fields.json`; likewise
    `task.create.json`). Every package that adds a field of a task adds the field's property there in its contract
    commit; a field without its property fails the hub's audit check, not only a review. The same holds for every
    other property of an audit detail; each has one owning package (the list: ADR-906 §11, "The audit detail of
    `task.fields`"): `status_id`, `from_status_id`, `transition_id`, `resolution_id`, `system` and the `reason`
    values `workflow_change` and `status_archived` WM-02; type, parent and colour WM-03; `sprint_id`, `points` and
    the `reason` values `sprint_complete`, `sprint_archived` and `parent_sprint` WM-07; the dates WM-09; the
    estimates WM-16b; `rule_run` (in `task.fields.json`, `task.close.json`, `task.watch.json` and `task.offer.json`)
    and the value `rule` of `by` in the existing `task.close.json` WM-14 – a rule that completes a task closes it
    through the fields route's code path and so writes `task.close` (ADR-906 §8 item 6); a reopening writes
    `task.fields` alone, the base has no action for it –, and the `reason` values `status_gone` and `failing` of
    `automation.disable` WM-14; `source` and `user_id` (the watcher) of `task.watch.json` and `task.unwatch.json`
    WM-16a; `log_id` and `seconds` of `task.worklog.json` and `task.worklog_void.json` beside their
    `remaining_before` and `remaining_after` WM-16b. **Every property of an audit detail is a scalar** – a string,
    a number, a boolean or null, never a list or an object: the base's readers drop a row whose detail holds
    anything else (`audit_row` of `src/agent_platform/inbox.py`, line 236; the web's `isAuditRow`), so a row with
    such a detail would vanish from the history. What needs several values is several properties or several
    rows. **Regenerate with
    the contract:** the hub checks a detail against `src/agent_hub/audit/detail_schemas.py`, generated from
    `contracts/audit/`; every package that adds or changes a detail contract regenerates that module in the same
    commit (`tests/platform/contracts/audit_details.py` fails otherwise). **Existing actions through existing
    code paths:** a package whose new function can reach an existing writer (a close, a stop of sessions, a topic
    move, an assignment) names in its scope the existing audit rows that writer produces and tests them with the
    new actor or cause.
12. **Vector files** of this design stand in sub-directories of `contracts/vectors/`
    (`environment/hosts.json`, `rank/midpoints.json`, `query/<area>.json`): a file directly in that directory is a
    crypto vector and must have its generated section in the runner's copy and its use in the web crypto suite
    (`tests/platform/runner/crypto/test_runner_vectors.py`, `web/tests/core/crypto/vectors.test.ts`).
13. **The agent tool and the switch.** A command learns the switch like the web client: once per command run it
    reads `features.work_management` of its signed `GET /v1/config` (the configuration route admits an agent key
    like every `GET`). Off, or an older hub whose answer has no `features`: the command ends with the refusal
    `work_management_off` (`agent_platform/work.py`) before any request to a route of the feature. On: a `404` of
    such a route means that the object does not exist or is not readable for the caller. The tool never guesses the
    switch from a `404`, reads no object first for that purpose and sends no probe request. A command on a route of
    an organization takes `--org` (required, the tool's convention, `src/agent_platform/customfields.py:1039`). An
    API path no route serves: on `develop` a `GET` or `HEAD` of such a path answers `404` without a query and
    `400` with one (the catch-all `not_found_page` of `src/agent_hub/static_routes.py`, line 176, declares no
    query names, so `check_query` of `src/agent_hub/http/pipeline.py` refuses a query; the router registers
    `HEAD` with every `GET`); a `POST`, `PUT`, `PATCH` or `DELETE` matches no route and answers `404` whatever
    the query, and a WebSocket upgrade is closed with code 1008; WM-01 (pull request #914) makes the `GET` and
    `HEAD` answer `404` whatever the query and states the rule in 03-api.md §1.
14. **Commands have one list.** The command of every route, with an option for the organization, for the object
    and for every field of the request, stands in the table "Routes and commands" of `agent-parity.md`, section
    "Work management (planned)"; a package builds exactly its rows and moves them into the checked tables of that
    document. ADR-906 names commands without options.
15. **Every write has its audit action.** A package gives each write route it adds its action of the list "Audit
    actions of this ADR" (ADR-906 §11) with its contract `contracts/audit/<action>.json` – archive and unarchive
    included. **Every `GET` has its read action:** a package gives each `GET` route it adds its `read_resource`
    and the action `read.<resource>` of the same list (the table "Each `GET` route has its read-log action" of
    03-api.md §4.18) – the entry in `contracts/enums/audit-actions.json`, the contract
    `contracts/audit/read.<resource>.json` in the base's form (the empty detail) and the regenerated
    `src/agent_hub/audit/detail_schemas.py`; without them the route's declaration fails at import
    (`make_spec` of `src/agent_hub/http/routing.py`). **Every route has its index entry:** a package enters each
    route it adds in `contracts/api/INDEX.json` (its method and path, its name, its `auth` and `rights`, its `request` and `response` contracts, its `read_resource` for a `GET`, its owner and its
    section of 03-api.md) and in the specification table `tests/platform/contracts/spec/endpoints-<package>.json`
    (`tests/platform/contracts/test_index.py` compares the two and fails for a route in one and not the other).
    **Every event kind has its three tables:** a package enters each event kind it adds in
    `contracts/enums/event-kinds.json` and in the kind tables of the hub, the runner and the web client –
    `src/agent_hub/log/events.py`, `src/agent_runner/crypto/log/events.py`, `web/src/core/log/events.ts` –, as
    the base's org-scope kinds `label.profile` and `view.profile` stand in all three; the runner's table is the
    twin of the hub's and holds a kind also when no device ever receives it (`device_pull: false`, ADR-455).
    **The switch and the kinds:** WM-01 built the gates of routes and of fields; no extension point of it gates
    an event kind. The first package that adds a kind – WM-10, with `filter.profile` – adds that gate in the
    hub's kind table (a kind rule names its feature, and while the feature is off the hub refuses the kind with
    `kind_not_allowed`, as rule 2 says) and tests it; every later package declares its kinds through it.
    **Every paged list names its `total`:** a package gives each list route it adds in the one paging form of
    03-api.md §4.18 the answer field `total` – the hub's count of the whole list under the request's filters,
    over tasks only of those the caller reads – and tests it against a list longer than a page (test
    WM-HUB-create).
16. **What this design fixes and what a package settles.** **Fixed here** (a change is a change of this design):
    the data model, the routes with their request and answer fields, the rights, the audit *actions*, the event
    kinds, the error codes and the values of `detail.reason`, the bounds, the pages and their routes, the
    commands and their options, the package boundaries and dependencies. **Settled by the owning package in its
    own pull request** – which writes the result into ADR-906 and `agent-parity.md` there (REVIEW.md, "A changed
    rule, an old text") and gets its own two reviews – five things, the same list wherever this rule is cited: (1) the
    entry field names of the two history readers (the History tab and `task history`); (2) the names of the JSON
    fields into which a command lifts a part of a refusal's `detail`; (3) the field names of a dry run's answer
    and of a tool error object (for example `topic key set`, `topic workflow set`); (4) further audit detail
    property names beyond those ADR-906 §11 lists; (5) the wording of the catalogs. **The parts that are lifted
    are fixed, only the field names are the package's:** the list "Refusals a command opens" of `agent-parity.md`
    names, per refusal, the part of its `detail` a user needs, and every command that can meet such a refusal
    lifts that part (by the pattern of `src/agent_platform/tickets.py:552` and
    `src/agent_platform/tasklinks.py:120`; a refusal is otherwise the tool's existing `hub_refused` with
    `hub_error`). **Who builds what** – as the table "Every function has one owner" of section 2 states it: the
    history entries (History tab and `task history`) of the new task fields and actions are WM-25's; the entries
    of an offer and the presentation of a rule's rows are WM-15's (web) and WM-14's (`task history`); a row of a
    kind another package adds later is built and tested by whichever of the two merges later; the lifting of a
    refusal's detail part is built by the package that adds the refusal for every command that exists when it
    merges, and by a later package for the commands it adds. **WM-26 checks completeness at the end:** every
    audit action of ADR-906 §11 has its entry wherever the base's readers show that kind of row, and every part
    of the list "Refusals a command opens" is lifted by every command that can meet its refusal.

## 2. The packages

"Hub" stands for hub, contracts and agent tool in one pull request; "Web" for the web client – with the one exception of rule 8: a web package that adds a page also enters it in the hub's `src/agent_hub/static_routes.py` and its test. **A second exception, the other way round, for one package:** WM-09, of kind "Hub", adds the reader option `tz` to the web's read helper of the readers (`web/src/core/work/`, WM-06) in the pull request that makes the hub take the parameter – the hub refuses a query parameter no route declares, so the entry cannot come earlier and must not come later – and owes the web unit test of that entry.

| ID | Title | ADR-906 | Kind | Depends on |
|---|---|---|---|---|
| WM-01 | Feature switch and extension points | §11 | Hub, Web | – |
| WM-02 | Workflows, statuses, transitions; the resolutions of the organization | §1 | Hub | WM-01, WM-10 |
| WM-03 | Issue types, hierarchy, keys per topic | §2 | Hub | WM-02, WM-10 |
| WM-04 | Theme: light and dark for the whole client, semantic tokens | §10.6 | Web, agent tool (one hub setting) | WM-01 |
| WM-05 | Rank and boards, `where` on the board routes | §3 | Hub | WM-02, WM-03, WM-10 |
| WM-06 | Work kit of the web client: lozenge, icons, avatar, key link, progress, drag and drop; the ticket parts of the existing row and card | §10.6, §10.7, §3.8 | Web | WM-04 |
| WM-07 | Sprints, backlog, story points; the sprint choice and figures of the board view | §4, §3.5 | Hub | WM-03, WM-05, WM-10, WM-16a, WM-16b |
| WM-08 | Task page: two columns, status button, type, parent, children, keys | §1, §2, §10.5 | Web | WM-02, WM-03, WM-05, WM-06 |
| WM-09 | Start and due date, timeline data; the overdue state with the reader parameter `tz` | §5 | Hub (with the second exception stated above the table: the entry `tz` of the web's read helper of the readers) | WM-02, WM-03, WM-05, WM-06, WM-10, WM-16a |
| WM-10 | Query core: grammar, vectors, the parser of the agent tool, `where` on the list and count routes, saved filters | §6 | Hub | WM-01 |
| WM-11 | Query language in the web client: the parser, the query field, saved filters, the query in the header search | §6, §10.3 | Web | WM-10, WM-18 |
| WM-12 | Report projections and report routes | §7.1, §7.2 | Hub | WM-02, WM-07, WM-16b |
| WM-13 | Reports in the web client | §7.2, §10.11 | Web | WM-12, WM-18 |
| WM-14 | Automation rules, runs, offers | §8 | Hub | WM-02, WM-03, WM-05, WM-07, WM-09, WM-10, WM-16a |
| WM-15 | Automation in the web client: rules of a project and of the organization, runs, the offer on the task | §8, §10.1, §10.11 | Web | WM-14, WM-08, WM-11, WM-19 |
| WM-16a | Watchers, notifications, mentions | §9.1–§9.4 | Hub | WM-01, WM-10 |
| WM-16b | Time logging and estimates | §9.5–§9.7 | Hub | WM-03, WM-10 |
| WM-17 | Watchers, notifications (the kinds of watchers and mentions, the preferences), mentions and time tracking in the web client | §9 | Web | WM-16a, WM-16b, WM-08 |
| WM-18 | Navigation: projects, the shell of a project's views (each view's entry comes with its page), header search and "Create" | §10.1–§10.4 | Web | WM-03, WM-06 |
| WM-19 | Project settings (with the quick filters of a board), the workflow editor, the resolutions, the organization's issue types | §1, §2, §3, §10.1 | Web | WM-02, WM-03, WM-05, WM-07, WM-11, WM-18 |
| WM-20 | Status board with its filter bar | §3, §10.11 | Web | WM-05, WM-08, WM-11, WM-18, WM-19 |
| WM-21 | Backlog and sprints, the sprint choice of the board, sprint and points on the task page | §4, §10.5, §10.11 | Web | WM-07, WM-20 |
| WM-22 | Timeline, start and due date on the task page | §5, §10.5, §10.11 | Web | WM-09, WM-08, WM-18 |
| WM-23 | Keyboard shortcuts, command palette, bulk edit | §10.8–§10.10 | Web, agent tool (one hub setting) | WM-08, WM-13, WM-17, WM-18, WM-20, WM-21, WM-22 |
| WM-24 | Dashboards and gadgets | §7.3 | Web, agent tool, hub and contracts (the event kind `dashboard.profile`, no table) | WM-11, WM-13, WM-18, WM-20 |
| WM-25 | Tickets keep working: table columns, grouping, history and import for the new fields | §1–§5, §9 | Web, agent tool | WM-02, WM-03, WM-06, WM-07, WM-09, WM-11, WM-16a, WM-16b |
| WM-26 | Acceptance: the eight flows end to end, screenshots, the specification marked built | all | E2E | all |

WM-16 of the first draft is two packages, WM-16a and WM-16b, so that the part every later package needs
(notifications) is early and the part that needs the hierarchy (time on a parent) waits for it.

**Why each dependency** (checked package by package against what its scope reads or extends):

| Package | Needs | Because |
|---|---|---|
| WM-10 | WM-01 | the query core comes before everything that uses a query: it needs only the switch and the columns a task has today; every later hub package registers the fields of its own columns (a file in `contracts/query/fields/`, one in `contracts/vectors/query/`, an entry of the hub's compiler) |
| WM-02 | WM-01; WM-10 | the switch, the field extension point and the object `task_reader`; it registers the query fields `status`, `statusChanged`, `resolution` |
| WM-03 | WM-02; WM-10 | it registers the transition condition `children_completed` in WM-02's catalog, relies on WM-02's status rule for a topic move and adds `keys` to WM-02's read of a topic's configuration; `children` in WM-01's `task_reader`; query fields `type`, `parent`, `epic`, `key`, `childrenOf()`. It needs neither the rank nor the points: the children are the existing task list with the filter `parent` in that list's orders (WM-05 adds `order=rank`), and the point sums of `children` are added by WM-07 |
| WM-05 | WM-02; WM-03; WM-10 | columns are statuses of a workflow; the swimlane `epic` reads `parent_id`, a card carries type and key; the board view, its column pages and the lanes route take `where` and use WM-10's compiler; query field `rank` |
| WM-16a | WM-01; WM-10 | the field extension point (which changes notify) and the object `task_reader`, which WM-01 introduces and to which it adds `watching` (it needs nothing of WM-03); query field `watcher`, `watchedByMe()` |
| WM-16b | WM-03; WM-10 | `time_children` sums over the children of a parent; the query fields of time |
| WM-07 | WM-05; WM-03; WM-16a; WM-16b; WM-10 | a sprint belongs to a board and extends the board view; sub-tasks follow their parent, an epic is in no sprint, and it adds the point sums to `task_reader.children`; `sprint.state` is a notification kind; a board that counts in `time` answers the remaining estimate of WM-16b in the board view and the backlog; query fields `sprint`, `points` and the sprint functions |
| WM-09 | WM-03, WM-05; WM-02; WM-16a; WM-10; WM-06 | the timeline lists epics and their children by rank; `due_date_required` is a transition condition; `task.due` is a notification kind; query fields `start`, `due`; the web's one read helper of the readers (WM-06), to whose reader options it adds `tz` when the hub takes it |
| WM-12 | WM-02, WM-07; WM-16b | the projections read status and sprint changes (sprint health is not its: WM-07 computes it from current rows); `unit=time` and `seconds_delta` read the remaining estimate from the audit rows `task.fields`, `task.worklog` and `task.worklog_void` of WM-16b |
| WM-14 | WM-10; WM-02, WM-03, WM-05, WM-07, WM-09; WM-16a | a condition is a `where` tree over the fields that name no task (the field files of WM-03 mark `parent`, `epic`, `key`, `childrenOf()` as naming one); triggers and actions read statuses, children, sprints of a board and due dates; `notify`, `add_watcher` and the offer use watchers and notification kinds |
| WM-08 | WM-02, WM-03; WM-05; WM-06 | status button, type, parent, children, key; the children are listed by rank (`order=rank`); the kit. It needs no `where` and so not WM-11: the parent picker lists the tasks of the task's workgroup with the plain filter `issue_type` (the types one level above) and the existing title search of the list |
| WM-18 | WM-03; WM-06 | projects are topics with keys, "Create" gets type and parent; the projects pages read the list of the topics' configuration, which WM-02 builds and WM-03 builds on; the kit. It needs no page of a project's views: it builds the shell around the discovered list of views, and `/o/:org/p/:topic` leads to the first view that exists, else to the task overview filtered by the topic |
| WM-11 | WM-10; WM-18 | the grammar, the vectors and `where`; the header item whose search it extends by the query |
| WM-17 | WM-16a, WM-16b; WM-08 | their routes; the detail column it adds time tracking and watchers to. It builds only the sentences of the kinds whose data WM-16a brings (`task.assigned`, `task.status`, `task.changed`, `task.mentioned`); the sentence of `sprint.state` is WM-21's and that of `task.due` WM-22's, so it needs neither WM-07 nor WM-09 |
| WM-19 | WM-02, WM-03, WM-05; WM-07; WM-18; WM-11 | workflows, types and key, board configuration; "Archive board" shows the refusal while a sprint is active and says that the future sprints are archived with it, which WM-07 builds; the navigation; the quick filters of a board are queries, edited with the query field |
| WM-20 | WM-05; WM-08; WM-18; WM-11; WM-19 | the board view; the card opens the task page and uses its status menu; the navigation; quick filters are resolved and split by the web query module; the notice of statuses in no column and "Configure board" link to `…/settings/boards/:board`, which WM-19 builds |
| WM-21 | WM-07; WM-20 (and through it WM-08) | sprints and backlog; the board gets its sprint choice, both share rows and drag; the detail column it adds sprint and points to; the sentence of the notification `sprint.state` names a sprint (`sprint.profile`, WM-07) |
| WM-22 | WM-09; WM-08, WM-18 | the timeline data; the detail column it adds the dates to; the navigation; the sentence of the notification `task.due` names the due date (`due_date`, WM-09) |
| WM-13 | WM-12; WM-18 | the report routes; the navigation |
| WM-15 | WM-14; WM-08; WM-19; WM-11 | rules and runs; the offer on the task page, the runs and the mark of a rule in its History tab (the mark is the actor of an audit row, kind `automation`, on the kinds of row the tab shows when this package merges, so it needs no entry of WM-25; a rule's row of a kind WM-25 adds is covered by whichever of the two merges later, rule 16); the organization pages of WM-19; a rule's condition is edited as a query |
| WM-23 | WM-08, WM-18; WM-17, WM-21, WM-22; WM-13, WM-20 | shortcuts act on the task page and the lists; the palette and the bulk bar offer status, assignee, sprint, points, watch and log work, whose controls and hub fields come with WM-17 and WM-21 (and through them WM-07, WM-16a, WM-16b); `g` then `b`, `l`, `t`, `r` lead to the board, the backlog, the timeline and the reports |
| WM-24 | WM-11; WM-13; WM-18; WM-20 | gadgets are saved filters and queries; report panels and figures; the navigation, to which it adds the entry "Dashboards"; the gadgets of sprint health link to the board, its one place (the hub's `sprint_health` is WM-07's, reached through WM-20) |
| WM-25 | WM-02, WM-03, WM-07, WM-09, WM-16a, WM-16b; WM-06; WM-11 | the columns, filters, groups, history entries and import columns of their fields (the status name is WM-02's); the type icon, the key link and the lozenge of the table's new columns are the kit's; the table's filters for the fields that have no plain filter of the list route (points, start date, the estimates, the status by name) are sent as `where`, built with the web query module of WM-11 – the hub filters, never the client (E-58); the rows of a rule are WM-15's (web) and WM-14's (tool); WM-25 covers a rule's row of a kind it adds when it merges later than WM-14 (in `task history`) or WM-15 (in the History tab), and it needs no dependency for that, because by then that package is merged (rule 16) |

Switching the feature on in STG and then in production is not a package: each is a one-line change of
`src/agent_hub/features.json` in a pull request of its own, after WM-26 (ADR-906 §11 item 5).

### Parallel groups

A package starts when everything it depends on is merged. The waves below are the earliest start; the packages of one
wave run in parallel.

| Wave | Packages |
|---|---|
| 1 | WM-01 |
| 2 | WM-04, WM-10 |
| 3 | WM-02, WM-06, WM-16a |
| 4 | WM-03 |
| 5 | WM-05, WM-16b, WM-18 |
| 6 | WM-07, WM-08, WM-09, WM-11 |
| 7 | WM-12, WM-14, WM-17, WM-19, WM-22, WM-25 |
| 8 | WM-13, WM-15, WM-20 |
| 9 | WM-21, WM-24 |
| 10 | WM-23 |
| 11 | WM-26 |

**Every function has one owner.** The functions that could fall between two packages, each with the one that builds
it:

| Function | Built by |
|---|---|
| the detail column of the task page with status, assignee, reporter, type, priority, labels, project, epic or parent, "Model", "Details", "Consumption" | WM-08 |
| sprint and points in the detail column and in "Create" | WM-21 |
| start and due date in the detail column and in "Create" | WM-22 |
| time tracking, "Log work" and watchers in the detail column; the mention picker; the notification preferences (a switch per kind) and the sentences of `task.assigned`, `task.status`, `task.changed`, `task.mentioned` | WM-17 |
| the sentence of the notification `sprint.state` | WM-21 |
| the sentence of the notification `task.due` | WM-22 |
| the sentences of the notifications `task.agent_offer` and `automation.notice` | WM-15 |
| the navigation entry "Dashboards" with its page | WM-24. **No entry before its page:** WM-18 adds "Projects" and builds the shell of a project's views from a discovered list (`web/src/core/work/projectViews.ts`); each view's entry is added by the package of its page – Board WM-20, Backlog WM-21, Timeline WM-22, Reports WM-13, Settings WM-19 –, "Workflows" and "Issue types" by WM-19, "Automation" by WM-15 |
| `/o/:org/p/:topic` | WM-18: it leads to the project's first existing view (Board, Backlog, Timeline, Reports, Settings) and, while none exists, to the task overview filtered by the topic |
| the children of a task: no route; the task list with the filter `parent` (WM-03), ordered by rank from WM-05 on; their progress `task_reader.children` (WM-03; the point sums WM-07); the ten rows on the task page and the filter `parent` of the task overview, which is their full list (WM-08) | as named |
| the sub-pages `/o/:org/t/:task/watchers` and `…/worklogs` (the full lists of watchers and of work logs, with edit and void of a log) | WM-17 |
| the resolutions: table, routes, `resolution.profile`, commands WM-02; the page `/o/:org/workflows/resolutions` WM-19 | as named |
| the estimate of a board in its unit (`points`, `time`, `count`) in the board view, the backlog and sprint health | WM-07 (it reads WM-16b's columns for `time`); in the reports WM-12 |
| sprint health: the object `sprint_health`, `summary.sprint` of the board view, `GET …/sprints/{sprint}/health`, `sprint health` WM-07; its one place, the summary of the board page, WM-20 (the sprint choice WM-21); the gadgets that link there WM-24 | as named |
| the five reports (burndown, burnup, velocity, cumulative flow, created against resolved): hub WM-12, pages WM-13 | as named |
| the key bindings, `/` and `c` included, in one registry | WM-23; WM-18 builds the header items without keys |
| the epic colour control and the parent picker | WM-08 |
| "only a scrum board has sprints": the refusal of a sprint on a kanban board (`board_not_scrum`) and of a change of a board's mode while it has an active or future sprint (`sprints_exist`) WM-07; the web sentence of the mode change WM-19, "Create sprint" offered on a scrum board only WM-21; the agent tool reports the hub's refusal in its existing form, `hub_refused` with `hub_error`, and lifts `detail.reason` into a field of its JSON object (agent-parity.md, "Refusals a command opens"; rule 16) | as named |
| what `POST /v1/tasks` gains (ADR-906 §10 item 4): `issue_type`, `type_id`, `parent_id`, `color` WM-03; `sprint_id`, `points` WM-07; `start_date`, `due_date` WM-09; `estimate_seconds` WM-16b – each with its option of `task capture`; in the "Create" form: type and parent WM-18, sprint and points WM-21, the dates WM-22 | as named |
| the marker `task: true` of a query field: the schema and `linkedTasks()` WM-10; `parent`, `epic`, `key`, `childrenOf()` WM-03; refused in rules by WM-14 | as named |
| the options of `task list` for the plain filters and orders | the package of each column; the one list is the table "Routes and commands" of agent-parity.md |
| the calm pages of one workflow (`…/:workflow`, `…/statuses`, `…/transitions`), of the types offered (`…/settings/types`, `…/all`) and of the board settings | WM-19 |
| what a bulk edit changes – one list in the web client and in `task bulk`: status, assignee, sprint, urgency, parent, points, labels, a custom field, watch | WM-23 |
| the groups of `group_by`: `statusCategory`, `priority`, `assignee`, `project` WM-10; `status` WM-02; `type`, `parent`, `epic` WM-03; `sprint` WM-07 | as named |
| the values of the task list's `order` and the parameter `direction` | the one list, with the owner of each value, is the table "The values of `order`" of 03-api.md §4.18; `direction` and the mapping of `ORDER BY` WM-10 (the agent tool) and WM-11 (web); the table's column sorts as requests with `order` WM-25 |
| the count of a group of the grouped table: for a group by a hub value from the counts route the page uses for its total, with `group_by` – the organization's route or `GET /v1/me/tasks/counts`, for any choice of organizations and workgroups (`group_by` on both routes WM-10, the table WM-25): the first page of `groups` with `limit=200`, and one counts request with the group's leaf in `where` for a group beyond it whose header is rendered in the window, at most 20 per read of the counters; over the loaded rows only for a group by a label or a custom field, and while a filter over a sealed value is active (D-906-11) | WM-25 |
| the projects pages `/o/:org/p` and `/o/:org/p/all` from the one hub list of the topics' configuration (its rows with `open_tasks`, its `total`): the list WM-02, the pages WM-18 | as named |
| the hub's numbers of a part of a list: `live_statuses`, `live_transitions` of a workflow's read WM-02; `offered`, `hidden` of a topic's types WM-03; `live`, `archived` of a topic's boards WM-05; `sprints_planned` of the backlog WM-07 | as named; shown by WM-19 and WM-21 |
| what holds for every writer: the triggers `task_status_sync` (WM-02), `task_key_assign`, `task_subtask_topic` and `task_tree_workgroup` (WM-03), `task_rank_assign` (WM-05), `task_sprint_topic` (WM-07) | as named |
| the read of a topic's configuration (`GET /v1/orgs/{org}/topics/work`, `…/topics/{topic}/work`, `topic work`): the route with `workflow_id` and `change_pending` WM-02, its field `keys {started}` WM-03 | as named; shown by WM-19 |
| archiving and unarchiving a board (the routes; no task is stranded): WM-05. The refusal while a sprint is active, the future sprints archived with the board, and archiving and unarchiving a sprint: WM-07 | as named; the dialogs WM-19 (board; it depends on WM-05 and WM-07) and WM-21 (sprint) |
| the view types `work.*` of `contracts/enums/ui-views.json` | the web package of the pages: `work.projects` WM-18, `work.settings` WM-19, `work.board` WM-20, `work.backlog` WM-21, `work.timeline` WM-22, `work.reports` WM-13, `work.automation` WM-15, `work.dashboard` WM-24 |
| the tokens of the work kit (category, type, priority and label colours in both themes) | WM-06; WM-04 builds the theme and the surface tokens only |
| type and parent in "Create"; the header search by key and title | WM-18 |
| a query in the header search; the query field; saved filters in the web client | WM-11 |
| `where` on the list and count routes, the request-line limit, the kind `filter.profile`, `task search` | WM-10 |
| `where` on the board view, its column pages and the lanes route | WM-05 |
| the lanes of a board: the first ten and `lanes_total` in the view, the paged lanes route (WM-05; `?sprint=` WM-07); the lanes on the board and `…/board/lanes` WM-20 | as named |
| the overdue state: `task_reader.overdue` and the reader parameter `tz` – in the hub's reader mechanism (`agent_hub/tasks/reader.py`), in the request contracts, as the entry of the web's read helper and as the tool's option `--tz` | WM-09 |
| the web's one read helper of the readers (its list of reader options, the re-read after frames through the base's throttle, the reload on a round) | WM-06 |
| the mark "Overdue" on the timeline, in the detail column and on rows | WM-22 (it shows `overdue`; it sends nothing itself) |
| the query fields of a column, with their vectors | the hub package that adds the column |
| the quick filters of a board: stored (`board.profile`) by WM-05, edited by WM-19, applied in the filter bar by WM-20 | as named |
| a rule's condition: stored and evaluated by WM-14 (the agent tool takes it and answers it as a query text with WM-10's module), edited in the web by WM-15 | as named |
| board columns that follow a status that goes; `unmapped_status_ids` | WM-05 (through WM-02's hook); shown by WM-20 and WM-19 |
| rules disabled when their status goes | WM-14 (through WM-02's hook); shown by WM-15 |
| the object `task_reader`: the object and the answers' `reader` / `readers` WM-01, `children {total, todo, inProgress, completed}` WM-03 and its point sums WM-07, `overdue` with the parameter `tz` WM-09, `watching` WM-16a, `time_children` WM-16b | as named; re-read by the web client after a frame of a task a page shows or of one of its children, once per window and page (ADR-906, Context, "Per-reader figures"): the one read helper in `web/src/core/work/` WM-06; the task page uses it with WM-08, and each list page for its list – the board WM-20, the backlog WM-21, the timeline WM-22, the table and list of the task overview WM-25 |
| the ticket parts of the existing row `TaskItem` and card `TaskBoardCard` | WM-06 |
| the label "Situations" of the task overview's board mode | WM-20, with the status board (only then does "Board" name a second thing; ADR-108's note) |
| the label "All tasks" of Home's link (one word for "dashboard") | WM-24 |
| the theme setting in the agent tool (`settings set --theme`) | WM-04 |
| the notifications `sprint.state` (WM-07), `task.due` (WM-09), `task.agent_offer` and `automation.notice` (WM-14), through WM-16a's function | as named |
| the status, key, type, sub-tasks and sprint of a task that moves to another topic | WM-02 (status; the resolution stays), WM-03 (key, type, sub-tasks), WM-07 (sprint) |
| the history entries of the new fields and of `task.rank`, `task.key`, `task.worklog`, `task.worklog_void`, `task.watch`, `task.unwatch`, `task.mention`; table columns, groups, import | WM-25 |
| the history entries of an offer (`task.offer`, `task.offer_answer`) | WM-15 (web History tab), WM-14 (`task history`) |
| a rule's changes in the history: the mark of a rule on an entry and the runs of rules in the History tab | WM-15 (web); the entry of `task history` of the agent tool identifies the rule and the run with WM-14 – each for the kinds of row its reader shows when it merges; a rule's row of a kind WM-25's entries show (a rule's `task.watch`) is built and tested by whichever of WM-25 and WM-14 / WM-15 merges later (rule 16) |
| the rows of a rule in the readers, for the kinds of row the readers show when each merges (`task.fields`, `task.close` with `by: "rule"`, WM-14's `task.offer` and `task.offer_answer`): the History tab and the actor's word on the audit page WM-15 (the key `audit.actor.automation`, an own branch in `web/src/core/tasks/history.ts` and `web/src/ui/task-tabs/history/HistoryTab.tsx`); `task history` WM-14 (an own branch in `src/agent_platform/taskhistory.py`, `by_agent` false) | as named; a rule's row of a kind WM-25's entries show (a rule's `task.watch`) is built and tested by whichever of WM-25 and WM-14 / WM-15 merges later (rule 16) |
| completeness of the readers and of the lifted refusals (rule 16): every audit action of ADR-906 §11 has its entry wherever the base's readers show that kind of row – the History tab and `task history` for the `task.*` actions, the actor's word on the audit page, which keeps showing the action as its code (`web/src/ui/screens/audit/AuditView.tsx`, lines 379–380; no change of that page) –, and every part of the list "Refusals a command opens" (a reason, the failed conditions, the allowed transitions, the stored version, the quota, the pointers) is lifted by every command that can meet its refusal | WM-26 (the acceptance, when every package is merged) |

Shared files and how the parallel packages avoid each other:

- **The task fields.** WM-01 turned the field handling of `src/agent_hub/tasks/fields.py` into the `TaskField`
  registry, a discovered extension
  point (`<area>/task_fields.py`, ADR-027 §4: files are added, lists are never edited), with today's four
  fields as its first entries and unchanged behaviour. A field entry names its check, its audit value, `notifies`
  (whether a change of it notifies the watchers with `task.changed`; declared since WM-01, read from WM-16a on)
  and `topic_move` (the value the field takes on a topic change when the request does not name it – applied
  whatever the feature switch says). WM-02, WM-03, WM-05, WM-07, WM-09 and WM-16b each add a file, and each adds
  its fields' properties to the closed audit contract `contracts/audit/task.fields.json` (rule 11). WM-02 adds
  `detail.reason: "feature_off"` to the registry's refusal of a switched-off field.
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
- **The query fields.** WM-10 reads `contracts/query/fields/` and `contracts/vectors/query/` as directories and
  discovers the compiler's fields (`<area>/query_fields.py:FIELDS`); each hub package after it adds its files and
  edits none of WM-10's.
- **A status that goes.** WM-02 builds the hook `<area>/status_gone.py:HANDLERS`, called in the transaction of an
  archive with `move_to` and of each step of a workflow change with the mapping; WM-05 (board columns) and WM-14
  (rules) add their handlers.
- **`task_reader`** is introduced by WM-01 – the object with `task_id` alone and the field `reader` / `readers` of
  the answers, filled through a discovered extension point (`<area>/task_reader.py`, read by `agent_hub/tasks/reader.py`), behind the switch – so
  that the packages that add a field need only WM-01 for it: WM-03 adds `children`, WM-09 `overdue`, WM-16a
  `watching`, WM-16b `time_children`, each a file of its own; no package puts a per-reader value into `task_row`.
- **`contracts/enums/ui-views.json`** gains one view type per web package (the owner table above); each adds its
  own entry in its own commit.
- **The kept values of the new task columns.** No package redefines the existing trigger `task_history` (two
  packages of one wave would overwrite each other's list). Each hub package adds a trigger of its own on `task`,
  `task_history_<area>` (`AFTER UPDATE`, `hub.keep_row()` with its columns as the watched columns – a table may have
  several history triggers, as `credential` and `device` have, 02-data-model.md §2.10): `task_history_workflow`
  (WM-02), `task_history_types` (WM-03), `task_history_rank` (WM-05), `task_history_sprint` (WM-07),
  `task_history_dates` (WM-09), `task_history_time` (WM-16b).
- **Web**: WM-06 owns `web/src/ui/work/`; a later web package that needs a building block to do more changes it in a
  small pull request of its own first (the rule of the calm pages). WM-18 owns the navigation, the routes file of the
  new screen area `web/src/ui/screens/work/` and the header items; the page packages add their screens below it.

## 3. Scope, areas and tests per package

### WM-01 – Feature switch and extension points

- **Scope (as built, pull request #914; ADR-906 §11 "The extension points as built by WM-01"):**
  `src/agent_hub/features.json` and `agent_hub.features` (schema, the environment of the hub, `enabled()`),
  its twin test with `agent_runner.github.approval_policy.environment_of` over
  `contracts/vectors/environment/hosts.json` (a sub-directory: rule 12);
  `features` in `GET /v1/config`; **a route of the feature** declared with `feature=` on the route, answered `404`
  while the switch is off; **the `TaskField` registry** at the hub (discovered `<area>/task_fields.py`; an entry
  names its check, its audit value, `notifies` – declared here, read from WM-16a on – and `topic_move`: on a topic
  change every registered field with a `topic_move` function that the request does not name takes that function's
  value, whatever the switch says); **the object `task_reader`** (`{task_id}` alone, the answer field
  `reader` of `GET /v1/tasks/{task}` and `readers` of `GET /v1/workgroups/{wg}/tasks`, filled by
  `agent_hub/tasks/reader.py` from discovered `<area>/task_reader.py`, never part of a frame, absent while the
  switch is off; the later routes that answer rows add `readers` themselves); in the web client the switch from
  the configuration (`core/work/`), the route handle `WORK_ROUTE` (not-found page while off) and `NavEntry.hidden`
  for the feature's navigation entries; in the agent tool `agent_platform/work.py` with the refusal "work
  management is switched off on this hub" (`work_management_off`), which a command gives from
  `features.work_management` of its signed `GET /v1/config`, read once per command run, before any request to a
  route of the feature (rule 13; a `404` of such a route is then "not found", never the switch). **Not in WM-01:** `detail.reason: "feature_off"` on the `400` of
  a switched-off field – WM-02 adds it, with the first such fields. **Follow-up:** the "planned" marks WM-01 could
  not turn – when #914 is merged before #906 – are turned by one pull request of its task once #906 is on
  `develop`; when #906 is merged first, #914 turns them itself (rule 10).
- **Areas:** `src/agent_hub/features*`, `src/agent_hub/config_api/`, `src/agent_hub/tasks/fields.py`,
  `src/agent_hub/tasks/` (the two answers), `contracts/api/config.response.json`, `contracts/api/objects.json`
  (`task_reader`), `web/src/core/work/`, `src/agent_platform/`.
- **Database:** none.
- **Tests:** hub (file forms, each environment, the guard, the unchanged fields route with full coverage of the
  changed functions, `reader` / `readers` with a test field, absent with the switch off and never in a frame);
  contract (config response old and new, the two task answers old and new); web unit (guard); agent tool
  (refusal).

### WM-02 – Workflows, statuses, transitions; the resolutions of the organization

- **Scope:** ADR-906 §1 completely: tables, the trigger `task_status_sync` – it only repairs the row as it would
  be stored: a `status_id` that is not a non-default status of the task's category in the workflow of its topic
  becomes NULL, a valid one stays (so a move between topics that share a workflow keeps the status), the
  resolution is cleared when the task is not completed, `status_at` is set on insert and on every status change;
  for every writer and whatever the switch says –, **the three default statuses of a workflow** (one per category,
  named in the creating request, set once, never archived; `status_id` NULL is the default status and its only
  stored form, the API answers the effective ID; a new task stands in the default status of the category it is created in
  – `todo` for a captured task, `inProgress` for a task created with its agent
  (`src/agent_hub/tasks/service.py:479`) – there is no "initial" status), the workflow routes (every stored
  value from the body with client-chosen IDs; a status's category and default flag and a transition's ends set
  once; **every archived status names `move_to`, whether tasks hold it or not, and the tasks are moved by the
  change job – no count of tasks, no bound, no `413`**; the mapping of a workflow change names **every live
  non-default status of the old workflow**; one change at a time per topic, and no archive of a status while a
  change is pending), **the resolutions of the organization** (the table `resolution`, its routes, the kind
  `resolution.profile`, the built-in "Done" as NULL on a completed task – NULL on any other task means no
  resolution –; an archived resolution stays on its tasks; no change of
  configuration touches a task's resolution), the status change through the fields route with `status_id`,
  `transition_id` and `resolution_id` (no transition route), the read `GET /v1/tasks/{task}/transitions`, the
  conditions that need only existing data (`assignee_required`, `resolution_required`, `actor_in`,
  `no_agent_working`; the conditions over children, points and dates are registered by WM-03,
  WM-07 and WM-09 with their columns; there is no condition over blocking tasks), **how the agent tool reports the new refusals** (its existing form,
  `hub_refused` with `hub_error`; the two new codes `transition_not_allowed` and `condition_failed` added to the
  tool's closed list `HUB_ERROR_CODES` in `src/agent_runner/sync/codes.py`, without which the tool cannot use the
  refusal; the parts of `detail` of its refusals that a user needs – the list "Refusals a command opens" of
  agent-parity.md – lifted into fields of the JSON object by every command that exists when it merges, with the
  field names it settles and an agent tool test of each (rule 16); an older tool prints `hub_refused` with `reason: "response_invalid"` for the new codes, ADR-906 §1 item
  9), the hub's own status changes
  (also while a workflow change is pending; **`POST /v1/tasks/{task}/close` is one of them:** the existing close
  route, the first prompt of a captured task and a reopening move the task to the default status of the target
  category without a transition or a condition check, ADR-906 §1 item 10 – only a status change through the
  fields route is checked against the workflow), the
  status of a task that moves to another topic (§1 item 14), the job `work.workflow_change` (per task whose
  effective status changes: the new `status_id` or NULL kept, `status_at`, one audit row with the status before
  and after; no other column), the kind
  `workflow.profile`, the hook for a status that goes (`<area>/status_gone.py:HANDLERS`, called with the mapping in
  the transaction of an archive with `move_to` and of each step of a workflow change; the refusal to save anything
  that names an archived status), the backfill of `status_at` (the newest audit row of a status change of the task
  where one exists, else `closed_at`, else `created_at`), the answer of the transitions read under the built-in
  workflow, **the exemption while the switch is off** (a condition whose satisfying field is a field of the
  feature is not checked then, ADR-906 §11 item 2: this package builds the rule and tests it for its own
  `resolution_required`; WM-07 tests it for `points_required` and WM-09 for `due_date_required`, each with its
  condition; `assignee_required`, `children_completed`, `no_agent_working` and `actor_in` stay checked), an archived status treated as invalid by
  the trigger, its query fields (`status`, `statusChanged`, `resolution`) with their vectors – the field file of `status`
  lists, beside the names of the statuses, the three category codes as the values "the default status of that
  category", and `status IS EMPTY` is `op_invalid` –, the key of a group of `group_by=status` (the status ID of
  an own status, the category code for a default status; the table "The groups of `group_by`" of 03-api.md §4.18), `task list --status`,
  **the value `status` of the task list's `order`** (by category, then the `position` of the status in its
  workflow, a default status first; `task list --order status`; each row of the answer carries `order_key`, by which the clients merge several
  workgroups – across workgroups whose topics have different workflows it compares the category, then the
  `position` –; sorted over the rows of one workgroup without an
  index of its own, as the base's `order=urgency` is), `live_statuses` and `live_transitions` in the read of one
  workflow (the hub's numbers of its live objects),
  one audit row per changed task, **the bounds** (ADR-906 §1, Bounds: the live objects, and the stored objects
  of a workflow and the stored resolutions of an organization, live and archived together, each `413
  quota_exceeded` with the scope `workflow` and its unit in the description of `detail.quota`), **the read of a topic's configuration** (`GET /v1/orgs/{org}/topics/work` and
  `…/topics/{topic}/work` with `topic_work {topic_id, workflow_id, change_pending, open_tasks}`, §1 item 16; WM-03 adds
  `keys`; **the list answers every topic of the organization** – each `ref` of a `topic.profile` event of its org
  scope, read through the new index `event_topic` –, by `topic_id` descending, paged with `total`, each row with
  `open_tasks`, the caller's count of the topic's tasks in no `completed` status, counted as the counts route
  counts over the readable workgroups (the base's index `task_wg_topic`); **the filter `?workflow=<id>`** – the
  topics that use that workflow, with its `total`, through the index `topic_workflow_use`; the list is the one
  source of the projects pages, WM-18, and its `total` with `?workflow=` the source of "projects that use it",
  WM-19), **what holds with the switch off** (§11 item 2: the transition checks, the pending-change refusal and
  the job `work.workflow_change` for a topic that has an own workflow), `detail.reason: "feature_off"` on the `400 request_invalid` of a switched-off field (in the `TaskField` registry's
  one refusal path and for the refused parameters of the list and count routes; contract `common.json`), the
  commands `workflow …` (with the options of ADR-906 §1), `resolution …`, `topic workflow
  set`, `topic work`, `task transition(s)`, `task edit --topic --status`.
- **Areas:** `src/agent_hub/work/workflows/`, `src/agent_hub/tasks/` (a field file, the status paths of close, reopen
  and first prompt), `src/agent_hub/db/migrations/`, `contracts/`, `src/agent_platform/workflows.py`.
- **Tests:** hub (every rule of §1 items 1–16, both writers of `status`, the trigger against the previous release's
  statements – a close, a reopening that must clear the resolution, a topic change to another workflow that must
  clear `status_id` and one to a topic of the same workflow that must keep it, an update that sets `status_id` to
  its old value –, a default status named by its ID stored as NULL and answered as its ID, a workflow created
  without or with two defaults of a category refused, a default status not archived and its flag not changed, a
  task in a default status across a workflow change (the column stays NULL, the audit row and `status_at` are
  written), a resolution archived while tasks hold it (no task changes), a completed task keeping its resolution
  across a topic move and a workflow change, an archive without `move_to` refused whether or
  not a task holds the status, an archive whose tasks lie only in workgroups the admin cannot read answered exactly
  like one without tasks, an archive while a change is pending refused, a mapping that misses an unused status
  refused, the bounds – of the live objects and of the stored ones, live and archived together (100 statuses and
  400 transitions per workflow, 100 resolutions per organization: an object added beyond is `413`, an archive
  and a restore at the bound are taken; the read of a workflow with archived objects answers all of them; the
  resolutions list paged with `?archived=true`) –, the order of each list of its routes as 03-api.md §4.18 names
  it, the change job with a restart in the middle and with
  a status change of the hub during it, an old client's requests unchanged with the default workflow and refused
  with the new codes only under an own workflow, a topic move with and without `status_id`, the topic read with
  and without rows and during a change, the list of the topics' configuration over more topics than a page –
  every topic of the organization, also one without a stored configuration and one without a task, a renamed one
  once, newest first, `total` right on every page, `open_tasks` for two callers who read different workgroups
  (each right, 0 for a caller who reads none of its tasks) – and with `?workflow=<id>` only the topics that use
  it, with its `total`, also after a topic changed its workflow, a status change checked and a pending change finished with the switch off,
  `status_at` on a category change with `status_id` NULL; WM-HUB-workflow, WM-HUB-writers, WM-HUB-causes,
  WM-HUB-topic-move, WM-HUB-rights, WM-HUB-nodelete); contract; agent tool.

### WM-03 – Issue types, hierarchy, keys per topic

- **Scope:** ADR-906 §2: type columns and tables, parent and its level rules, **a tree in one workgroup** (a
  `parent_id` of another workgroup refused like an unknown one; a task's workgroup never changes, so there is no
  move to handle; the trigger `task_tree_workgroup` on INSERT and UPDATE OF `parent_id`, `wg_id` as the guard of
  "parent and child share the workgroup" for every writer), **the children without a route of their own** (the filter `parent` of the task list, in that list's
  orders – `order=rank` comes with WM-05 –, and `children {total, todo, inProgress, completed}` in `task_reader`, and **`epic_id` in `task_row`** (ADR-906 §2 item 5: the task's epic – its parent of level epic, for a sub-task its parent's parent –, the same for every reader, derived when the row is answered, no column; when a story's `parent_id` changes the hub sends the frames of its sub-tasks as well; the one source of a task's epic for the board's epic lanes, WM-05, the timeline, WM-09, and the table's group, WM-25);
  WM-07 adds the point sums), the epic colour (only on an epic; cleared by the hub when the type changes away
  from that level), the full list of `PUT …/topics/{topic}/types` (an omitted stored row is `400`; hide and show
  with `hidden`), `task list --type --parent`, the start of a topic's keys (`POST …/keys/start`, with adoption of an
  existing list; no migration assigns a key), the counter and `task_key`, a key for every task that gets a topic
  with keys, the key, type and sub-tasks of a task that moves to another topic (§1 item 14, §2 item 6: all
  sub-tasks or none, `403 forbidden` with `subtasks_not_writable` when one cannot be written by the caller; a
  sub-task that gets a parent of another topic is moved the same way), key
  resolution by a current or an ended key, the kinds `type.profile` and `topic.work`, **the quota scopes it extends, each with its unit in the
  description of `detail.quota` of `contracts/common.json`** (the own types – 50 live and at most 100 stored, live and archived together, so that the list of a topic's
  types holds at most 105 rows – use the existing scope `org`:
  "the own issue types of an organization, in types"; the 500 children of a parent the existing scope `task`: "the
  children of a task, in tasks" – as that description names the links "in links"; WM-16a adds "the open watchers
  of a task, in watchers" and WM-16b "the live work logs of a task, in logs" to `task` the same way), the new
  error code `hierarchy_invalid` in the tool's closed list `HUB_ERROR_CODES` (`src/agent_runner/sync/codes.py`;
  WM-02 adds `transition_not_allowed` and `condition_failed` there), the dry run of `topic key set` as fields of
  its JSON object – what it would adopt, always the notice that tasks of the topic the caller cannot read get new
  numbers (the tool cannot count them), and the rows that stop it; the field names are this package's, rule 16 –,
  the parts of the `detail` of its refusals lifted by its commands (rule 16), the field `keys {started}`
  of WM-02's `topic_work` (no last number; the start answers `{adopted}`), the triggers `task_key_assign` and
  `task_subtask_topic` (a key and the sub-tasks' topic for every writer of `topic_id`; `topic_id` watched by
  `task_history_types`), the start of the keys under the row lock of the organization's `task_counter` row, which
  `task_key_assign` takes as well, with its audit row `topic.keys_start` (the admin and the number of adopted
  items, also for a topic without tasks), archive and unarchive of an
  own type with the audit rows `issue_type.archive` and `issue_type.unarchive` (an archived type stays on its
  tasks; `level` set once), a move that is refused for the moved task's type only (its sub-tasks keep theirs), the type change that parent or children
  forbid (`409 hierarchy_invalid`), the groups `type`,
  `parent` and `epic` (by the row's `epic_id`) of `group_by`, the values `number`, `key` and `type` of the task list's `order`
  (the table "The values of `order`" of 03-api.md §4.18: `number` through the base's unique constraint
  `task_org_number`; `key`, the number of the open key, valid only with the plain filter of one topic and read
  through the primary key of `task_key`, refused for a topic whose keys are not started with `400` at `/order`
  and `detail.reason: keys_not_started` – the reason added to the `detail.reason` values of
  `contracts/common.json` and lifted by `task list --order key` (agent-parity.md, "Refusals a command opens") –;
  `type` by level, built-in code and own type, with `order_key` in each row of the answer, by which the clients
  merge several workgroups), `offered` and `hidden` in the read of a topic's
  types (the hub's numbers of the types it offers and hides), the condition
  `children_completed`, the rule that a sub-task always has
  its parent's topic while an epic may hold children of
  other topics, its query fields
  (`type`, `parent`, `epic`, `key`, `childrenOf()`, the four of them marked in their field file as naming a task,
  which WM-14 refuses in a rule), the commands. **Keys and the switch:** the start route and the
  key routes are gated; a topic whose keys were started numbers every task that gets it whatever the switch says.
- **Areas:** `src/agent_hub/work/types/`, `src/agent_hub/work/keys/`, a task field file, a condition file,
  migrations, `contracts/`, `src/agent_platform/issuetypes.py`, `topickeys.py`, the `--task` resolver of the agent
  tool (keys and `#number`).
- **Tests:** hub (levels in every combination, a type change with children, the 500 bound, the start with and
  without items, repeated, and with tasks in workgroups the caller does not read, the counter under concurrent
  creations, a move between topics and back, ended keys resolving and never given again, a type the target does not
  offer, sub-tasks moving with their parent, a move refused whole for a sub-task the caller may not write, a
  sub-task re-parented into another topic, a parent of another workgroup refused with the same answer as an
  unknown ID, a bare statement that would give a task a parent or a child of another workgroup refused by the
  trigger, the children list by the filter `parent` and the progress in `reader.children`, `keys` of the
  topic read before and after the start, the start racing an insert and a topic move (every task numbered once),
  `order=key` with the filter of a topic with started keys (every task of the topic, in the order of its open
  key numbers, in both directions), without that filter (`400` at `/order`) and for a topic whose keys are not
  started (`400` at `/order`, `detail.reason: keys_not_started`), `order=type` over built-in and own types of the
  three levels with `order_key` in every row and two workgroups merged by it,
  a task inserted and a task moved by a statement of the previous release in a topic with keys (key
  given, sub-tasks follow, the old topic kept in `row_history`), the exception of running numbers and nothing
  beyond it; WM-HUB-types-keys,
  WM-HUB-writers, WM-HUB-causes,
  WM-HUB-topic-move, WM-HUB-rights, WM-HUB-nodelete); contract; agent tool (dry run and apply of `topic key set
  --adopt-field`, its sentence about tasks it cannot read, `--task KEY-1` everywhere).

### WM-04 – Theme

- **Scope:** ADR-906 §10 item 6: the scales as CSS variables with a light and a dark set, the semantic surface
  tokens, the setting `theme` (`system`, `light`, `dark`) with its hub column (contract `me-settings-put.*`), the
  control in "Preferences" and the agent tool's `settings set --theme`, every
  existing screen checked in dark (surfaces that used a literal white), the charts and the dark blocks that stay
  dark, the contrast pass of the end-to-end suite in both themes.
- **Areas:** `web/tailwind.config.*`, `web/src/index.css`, `web/src/ui/` (class changes only), `web/src/ui/settings/
  sections/`, `src/agent_hub/me/`, `contracts/api/me-settings*`, 06-web.md §12.3a.
- **Tests:** web unit (theme choice, system changes); end-to-end (axe contrast on every route in both themes, the
  setting on a second browser); hub (the setting).
- **Note:** a change of presentation only; it touches many screens and conflicts with every open web pull request,
  so it starts early and merges fast.

### WM-05 – Rank and boards

- **Scope:** ADR-906 §3 at the hub: `task.rank` with its backfill, the trigger `task_rank_assign` (every new task, whatever
  the switch says; it creates the organization's `task_counter` row when it is missing and takes its row lock
  itself) and the rank module, the write-only
  `rank` of the fields route (alone or with `status_id`, one transaction), `POST /v1/tasks/rank` for several tasks,
  the audit row `task.rank` of a person's move and the kept ranks of a spread, `order=rank` (also for the children of a task, the list with the filter `parent`; `task list --order rank`), the
  rank as the third recorded exception of rule 2a, boards, at most ten live columns and at most 50 stored, live
  and archived together (`413 quota_exceeded`, scope `board`), and the status map (**a default
  status is stored by its category in `board_column_status`, in every workflow, so its column follows a workflow
  change and a board made under the built-in workflow keeps its columns**; a new board names its `topic_id`, which never changes; the hub
  gives its position; a column is archived by `archived: true` in the board's `PUT` and its statuses are mapped in
  the same body or named in `unmapped_status_ids`), the read of one board, at most ten live boards per topic and their list with the archived ones
  (`?archived=true`) and with `live` and `archived`, the hub's numbers of the topic's live and archived stored
  boards, `org_id` on `board_column` and `board_column_status`, archiving a column as final (no
  restore), the computed
  default board with its address `default-<topic id>` wherever a route names a board, archiving and unarchiving a
  board with `board.archive` and `board.unarchive` (no task is stranded; the computed default returns after the
  last stored one; WM-07 adds the refusal while a sprint is active and the archiving of its future sprints), the board view and the column pages without sprints (WM-07 adds the sprint choice and the sprint
  and estimate figures), **the lanes bounded and paged** (the view answers the first ten lanes and `lanes_total`;
  `GET …/boards/{board}/lanes` pages every lane with its count in the one paging form, both by `count` descending,
  then `key`, the lane without a value last; its read action `read.org.board.lanes`), `where` on the three board
  routes with WM-10's compiler, swimlane keys (the epic of a card is
  found through the card's own parents, which are in its workgroup; an epic of another topic included), `over_limit`, the handler for a status that goes (the columns follow the
  mapping) and `unmapped_status_ids`, the kind `board.profile` with pinned quick filters and the bounds of its body (ADR-906 §1, Bounds: at most 50
  column names, ten quick filters, a query of at most 2 000 characters), its query field `rank`, the
  commands.
- **Areas:** `src/agent_hub/work/rank/`, `src/agent_hub/work/boards/`, a task field file, migrations, `contracts/`
  (with `vectors/rank/midpoints.json`), `src/agent_platform/boards.py`.
- **Tests:** hub (midpoints and the spread against the vectors, concurrent moves, two and twenty tasks created at
  once in one organization with distinct ordered ranks, the first task of an organization inserted with a named
  number (no counter row yet), a task created with the switch off, 100 tasks, a rank
  request with one task the caller may not write (`403`) and with one the caller cannot read (`404`, as an unknown
  one), a board created without and changed to another `topic_id`, `over_limit` per reader, the default board of the default and of an own workflow, a status
  in no column, the columns of the default statuses through a workflow change and from the built-in workflow to an
  own one (every task with `status_id` NULL stays on the board), an eleventh live column and a 51st stored column refused
  (`413`), a column archived with
  and without a new place for its statuses, the completed window, lanes (the
  lane of a sub-task is its story's epic – the key of a lane is the `epic_id` of the card's row, WM-03's one source of a task's epic, not a second computation –; no lane of a task the caller cannot read; a board with thirty lanes: the view answers ten and `lanes_total` 30, the lanes route pages all thirty in the stated order with `total`, and both count the same cards under a `where`), a board archived and taken back, the last board archived, readable
  workgroups only; WM-HUB-rank-board, WM-HUB-rights,
  WM-HUB-nodelete); contract; agent tool.

### WM-06 – Work kit of the web client

- **Scope:** `web/src/ui/work/`: `Lozenge` (extends the calm `StateLabel`), `TypeIcon`, `PriorityIcon`, `Avatar`,
  `KeyLink`, `Progress`, the icon data with the licence note, the drag-and-drop layer (pointer, touch and keyboard,
  live announcements, reduced motion) over `@dnd-kit` with its decision note; a kit page for the screenshots.
  **No card and no row of its own:** the package extends the existing `TaskBoardCard` and `TaskItem`
  (`web/src/ui/screens/tasks/TaskItem.tsx:355` and `:301`) by an optional set of ticket parts (key, type icon,
  priority icon, avatar, labels, epic badge, points, lozenge, progress) that the status board, the backlog and the
  timeline switch on; without them both render exactly as today, which the existing tests of the task lists and of
  the situation board keep proving. **The one read helper of the readers** (`web/src/core/work/`; ADR-906,
  Context, "Per-reader figures"): every read of the web client that answers `reader` or `readers` goes through
  it, and it adds the reader's request options to each – one list in this helper, empty in this package; the
  entry `tz`, the browser's time zone, is added to it by WM-09 in the pull request that makes the hub take the
  parameter (the hub refuses a query parameter no route declares, `check_query` of
  `src/agent_hub/http/pipeline.py`, so no client sends it earlier) –, and it re-reads a page's readers after a frame of a task the page shows or of a child
  of a parent it shows – the page repeats the list reads it has made, every loaded page of every list request
  it shows (per workgroup, per column, per backlog list, the pages of "Load more" included), and `GET
  /v1/tasks/{task}` only for the task page –, the figure of a task shown as loading until the read that answers
  it is there, never as the value read before, a failed read shown as failed. **Bounded per page by the base's
  throttle:** the re-read runs through `throttled` of `web/src/core/attention/load.ts` with its window
  `SUMMARY_MS`, which this package exports from that module (no second throttle, no second window), so a burst
  of frames costs a page one repetition of its loaded reads per window – bounded by what the page has loaded,
  not by the number of frames –; and a page reads again on every round of the live channel through the existing
  `useLiveReload`. The helper keeps no reader past a frame; if its state takes a form that
  `web/tests/core/database-truth.test.ts` looks for (a module-level map in a module that reads the hub), this
  package extends that test's list with the entry and its reason. The progress part of the row and the card
  shows its figure through the helper, and the task page and every list page of the later packages use it.
- **Tests:** web unit (every component and state, the keyboard drag; the helper: an option of its list is sent
  with every reader read; a frame of a shown task and a frame of a child each cause one read of the page, the figure is loading
  until the answer; frames of a hundred shown tasks inside one window cause one repetition of the page's loaded list reads – every
  loaded page of every list request, a page of "Load more" included – and no read per task or per frame;
  a call inside the window is answered by one read at its end; a new round of the live channel causes a read;
  a failed read shows its failure; `database-truth.test.ts` stays green; test WM-WEB-reader); end-to-end (the kit page in both themes and
  sizes, axe).

### WM-07 – Sprints, backlog, story points

- **Scope:** ADR-906 §4 at the hub: sprints and their routes (sprints only on a board of mode `scrum`: a sprint on a kanban board and a change of a board's mode while it has an active or a future sprint are `409 conflict`; the list of a board with `?state=`, also the closed
  and the archived ones, the read of one sprint, the
  `PUT` that creates one with its `board_id` and the hub's next number), `task.sprint_id` and `task.points` through
  the fields
  route (no sprint-tasks route), start, complete with the move of the open tasks the caller may write and the
  answer `{sprint, moved, to_backlog, left}` (each number over tasks the caller reads), **archiving a future
  sprint** (its writable tasks back to the backlog with `reason: sprint_archived`, answer `{sprint, to_backlog,
  left}`) and its unarchive, the trigger `task_sprint_topic` (a task that changes its topic by any writer leaves a
  sprint of another topic), the group `sprint` of `group_by`, **the sprint part of archiving a board** (WM-05's route: `409 conflict` `sprint_active`, the future
  sprints archived with it), the backlog answer (open tasks in no sprint or in a closed or archived one; `sprints_planned`, the number of the
  board's future sprints) and its
  pages (they answer `readers` through `reader.readers()` and so take the reader parameter `tz` through the
  reader mechanism once WM-09 is merged – this package declares no `tz` of its own), the value `points` of the task list's `order` (`task list --order points`; index `task_points`), the
  list of a board's sprints through the index `sprint_board`, the sprint
  of a task that moves to another topic, kanban `backlog_split` (the backlog is the default status of `todo`; a task created with its agent starts in
  `inProgress` and is therefore never in that backlog), **the sprint of a sub-task – the one rule of ADR-906 §4 item 2** (the hub sets it to the followed sprint:
  the parent's sprint while that is `future` or `active`, else none – when the parent's sprint changes, when the
  sub-task is created and when it gets another parent; a completed sub-task in a closed sprint keeps it, and no
  task enters a closed or archived sprint; on completion an open sub-task follows its parent or, when its parent
  stays in the closed sprint, gets none; a `sprint_id` in a request for a sub-task other than the value it has or
  the followed sprint, and any for an epic, is `400` at `/sprint_id`), the audit detail properties `sprint_id`, `points` and
  the `reason` values `sprint_complete`, `sprint_archived` and `parent_sprint` in `contracts/audit/task.fields.json`
  (rule 11),
  **the sprint choice `?sprint=` and the sprint and estimate figures of the board view and its column pages, and
  `?sprint=` on the lanes route** (hub and contract of WM-05's routes), **every figure in the board's unit** (`estimate {unit, …}`: points, the
  remaining time of WM-16b, or the count – in the board view and the backlog), **sprint health** (the object
  `sprint_health` from the sprint's dates and the current rows, as `summary.sprint` of the board view and alone
  by `GET …/sprints/{sprint}/health`; `sprint health`), the point sums of
  `task_reader.children`, `task list --sprint`, the kind
  `sprint.profile`, the condition `points_required` (not checked while the switch is off, with its test: `points`
  is refused then, ADR-906 §11 item 2), the notification `sprint.state` through WM-16a's function, a
  sprint started empty, the bound of the target sprint on completion (`moved`, `to_backlog`, `left`), one audit row
  per task whose sprint changes (also sub-tasks that follow), its query fields (`sprint`, `points`, the sprint
  functions), the
  commands.
- **Areas:** `src/agent_hub/work/sprints/`, `src/agent_hub/work/boards/` (the view), a task field file, a condition
  file, migrations, `contracts/`, `src/agent_platform/sprints.py`.
- **Tests:** hub (one active sprint under concurrent starts, complete into the backlog and into a sprint as a caller
  who may write every open task, as one who reads but may not write some (`left`) and as one who does not read some
  (counted in no number), sub-tasks follow their parent with the same `left`, a sub-task created under and
  re-parented to a parent in a future, an active, a closed and an archived sprint and to one without a sprint (the
  followed sprint or none; never a closed or archived one), a completed sub-task of a closed sprint re-parented
  (keeps its sprint), an open sub-task of a completed parent on completion (none), a sub-task created with a
  differing `sprint_id` refused, a future sprint archived with tasks of
  the three kinds, an active and a closed sprint not archived, a board archived with an active sprint (refused) and
  with future sprints, a sprint on a kanban board refused (`board_not_scrum`), a scrum board with an active and with a future sprint not changed to kanban (`sprints_exist`) and changed once they are completed or archived, a sprint created without and with another `board_id`, the read of one sprint, the board view
  by sprint, the board view and the backlog of a board that counts in points, in time and in tasks, bounds, a closed sprint refuses changes; WM-HUB-sprint, WM-HUB-topic-move, WM-HUB-rights, WM-HUB-nodelete);
  contract; agent tool.

### WM-08 – Task page

- **Scope:** ADR-906 §10 item 5 and the web parts of §1 and §2: the two-column Details tab, the status button with
  the hub's transitions and refusals (a blocked transition with its reason; of the controls that lift a block this
  package builds "Assign" and the resolution – "Set points" comes with WM-21, "Set the due date" with WM-22), the
  resolution dialog, type, parent picker (tasks of the same workgroup, by the plain filter `issue_type`; narrowing by a typed text is the
  client's bounded scan over opened titles, as in the task overview – titles are sealed and the hub has no title
  search; no `where`),
  the children – ten rows by rank with their progress (`reader.children`) and "Show all {n}" into the task overview
  filtered by this parent, **and the filter `parent` of the task overview**, which is the one place of that full
  list (no `?show=` view) –, the reader of the task and of each child row read again on a frame of that task or
  of one of its children (the re-read of WM-06), the epic colour control on an epic's page, the epic
  badge, keys in the title, the rows, the links and the browser tab, the key links in chat and whiteboard texts.
- **Areas:** `web/src/ui/screens/task/`, `web/src/core/work/`, `web/src/ui/task-tabs/chat/` (key links),
  06-web.md §5.2b.
- **Tests:** web unit; end-to-end desktop and phone (a custom workflow walked on the task page, a refused transition,
  a sub-task created under a story, an epic's progress – also after a second account completed a child: the
  hub's new progress, never the one read before –, a task moved to a project with another workflow).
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

- **Scope:** ADR-906 §5 at the hub: the two columns, filters and the values `due` and `start` of the task list's
  `order` (`task list --due-before --due-after --order due|start`; indexes `task_due`, `task_start`), the timeline route with epics and
  children by rank (each row with its `epic_id`, WM-03's one source of a task's epic), spans and late links (the progress of an epic's children is `readers[].children`, not a field
  of the row), **the overdue state** (ADR-906 §5 item 1: `overdue` in `task_reader`, a file of WM-01's extension
  point – true for a task in no `completed` status whose `due_date` lies before the current day of the time zone
  the request names, an unknown name `400` at `/tz`, without it the UTC day –; **`tz` as a parameter of the reader
  mechanism:** WM-01's point passes a field only `(connection, user, tasks)`, so this package extends
  `agent_hub/tasks/reader.py`: the reader's request options, the query parameter `tz`, are declared there once as
  one dependency, are a required argument of `reader.readers()` and reach every field function; every route
  answers `reader` or `readers` only through `reader.readers()` and so takes `tz`, whichever package built it;
  the request contracts of these routes gain `tz` from one shared definition in `contracts/common.json`; **in
  the web client the entry `tz` of the one read helper of the readers** (`web/src/core/work/`, WM-06: this
  package adds the browser's time zone to the helper's list of reader options, so every reader read of every
  page sends it – the one web change of this package, in the pull request that makes the hub take the
  parameter); in the agent tool the one shared option `--tz` of the commands that print readers,
  agent-parity.md, "The reader's day"), the condition `due_date_required` (not checked while the switch is off, with its test: `due_date`
  is refused then, ADR-906 §11 item 2), the notification `task.due` with the
  daily job `work.due` through WM-16a's function (the day before and the due day as UTC days, the job once after
  00:00 UTC), the commands.
- **Tests:** hub (the date check, spans from the children, late links, the window bound, `overdue` at a fixed
  hub time for a task due yesterday, today and tomorrow in a time zone east and one west of UTC and without `tz`,
  never for a completed task, an unknown `tz` refused – on every route that answers `reader` or `readers`,
  found by the test from the routes that call `reader.readers()`, not from a list –, `task.due`
  only to an assignee who reads the task, on the two UTC days and once each; WM-HUB-timeline, WM-HUB-reader, WM-HUB-rights); contract; agent tool;
  web unit (the entry of the read helper: the browser's time zone is sent as `tz` by every read that answers
  `reader` or `readers` – the task page's read and each list read –, with full coverage of the changed helper
  code under the thresholds of the web suite; WM-WEB-reader).

### WM-10 – Query core: grammar, vectors, the agent tool's parser, `where` at the hub

- **Scope:** ADR-906 §6, built early so that everything that uses a query comes after it: `contracts/query/`
  (grammar, errors, and `fields/` as a directory with the file of the fields a task has today: `project`,
  `statusCategory`, `priority`, `assignee`, `reporter`, `created`, `updated`, `resolved`, `workgroup`, `agent`, the
  sealed fields, `currentUser()`, `linkedTasks()`, the date functions; `kinds.json`, the closed list of value kinds
  with the way each is resolved, among them `named` with an event kind and the path of the name, so that a later
  field file needs no change of a parser; the marker `task: true` of a field or function whose value is a task,
  set here on `linkedTasks()`), `contracts/vectors/query/` (a directory),
  the Python parser, resolver, splitter and completion (`src/agent_platform/query/`); at the hub **no new route**:
  the filter `where` on `GET /v1/workgroups/{wg}/tasks` and on `GET /v1/orgs/{org}/tasks/counts`, the counts'
  `group_by` and `groups` for the groups of today's columns (`statusCategory`, `priority`, `assignee`, `project`;
  a group is registered with its field, so `status`, `type`, `parent`, `epic` and `sprint` come with WM-02, WM-03 and
  WM-07; **the parameter `direction`** (`asc` | `desc`) of the task list's `order`, for the nine orders the
  route has (`created`, `activity`, `urgency` and the six consumption figures) and for every order a later
  package adds – without it each keeps the direction it has, an unknown value is `400` at `/direction`, and the
  cursor keeps its names `before` and `next_before` under either direction –, and the mapping of `ORDER BY` a hub field to `order` in
  the tool's parser – the fields the table "The values of `order`" of 03-api.md §4.18 names, each from the package of its order; a sealed field sorts the scanned rows; any other field is `op_invalid`; **the one comparison of the merge**, shared by every command that lists several workgroups: by the row field the order table names, then by the task ID in the direction of the order, a task without the value last in both directions, as the hub orders; the resolver's values of a field as its field file lists them (for `status` also the three category codes); the key and the selecting leaf of each group as the table "The groups of `group_by`" of 03-api.md §4.18 states them; **names over several organizations** (ADR-906 §6 item 4): a name is resolved separately in each organization a request covers, the leaf carries the IDs of all of them as one `IN` list within the bound of 100 values (beyond it `too_long`), `value_ambiguous` only within one organization, `value_unknown` only when unknown in every covered one – with its group of the shared vector files; **the groups paged** in the one paging form – `cursor`, `limit`, `next_cursor`, by `count` descending,
  then `key`, with `groups_total` and `groups_rest`, ADR-906 §6 item 4 –, so the answer stays bounded; **the same `where` and `group_by` on `GET /v1/me/tasks/counts`** – the same registration of groups, answer fields, paging, order and timeout; without them the request and its answer unchanged; only tasks of workgroups the caller reads, as today), with the compiler of the tree and its discovered fields (`src/agent_hub/work/where/`);
  the request-line limit of 8 KiB in the hub's start code and the runbook; the kind `filter.profile` – and with
  it, as the first kind of the feature, **the gate of event kinds by the switch** in the hub's kind table
  (`src/agent_hub/log/events.py`: a kind of a switched-off feature is refused with `kind_not_allowed`; rule 15),
  tested with the switch on and off; the commands
  `task search`, `task list|overview --query` and `task filter …`, which list several workgroups as the tool does
  today. **Not in it:** the device route and the session tool `list_tasks` get no `where` and no `query` (§6 item
  6a). Every later hub package adds the fields of its columns: its file in `fields/`, its vectors, its entry of the
  compiler, and tests them (WM-HUB-where).
- **Tests:** contract (every vector parses in Python; the grammar file and the fields file agree with the parser's
  tables; the changed request and response schemas with old and new fixtures); hub (WM-HUB-where: every field and
  operator against real rows, every function, combined with the existing filters, orders and cursors, the unchanged
  answers without `where`, the bounds, the statement timeout, readable workgroups only, an injection attempt in
  every value position; `groups` over more groups than a page: every page in the stated order, `next_cursor`,
  `groups_total` and `groups_rest` right on each, the counters over all rows on every page, `cursor` or `limit`
  without `group_by` refused); agent tool (split and bounded scan, merge over workgroups, saved filters, a query
  within its bounds whose `where` is longer than 6 000 characters ends with `too_long` before any request).

### WM-11 – Query language in the web client

- **Scope:** the TypeScript parser, resolver, splitter and completion (`web/src/core/query/`) against the same
  vector files (it reads the directories and implements every value kind of `contracts/query/kinds.json`, so a
  field a later hub package adds with a field file of those kinds needs no change here; a field that needed a new
  kind would change `kinds.json` and both parsers in its own package, and no package of this list does); the shared
  query field (`web/src/ui/work/QueryField`: completion, inline errors – among them `too_long` for a query whose
  resolved `where` passes 6 000 characters, shown on the whole query, no request sent –, the attention state of a
  query that does not resolve), which WM-19, WM-20, WM-15 and WM-24 use; the switch "Filters | Query" of the task overview, "Show as
  query", saved filters in the views menu, the query in the fragment; `ORDER BY` a hub field as a request with
  the task list's `order` and `direction` (the fields the table "The values of `order`" of 03-api.md §4.18 names), a sealed field as a sort of the
  scanned rows (D-906-11), any other field the inline error `op_invalid`; names resolved per organization where the overview covers several, by the rule and the vectors of ADR-906 §6 item 4; the merge of several workgroups by the row field the order table names, `order_key` for `status` and `type`, with the tie-break and the place of a missing value of that table's lead; the values of `status` with the three category codes; **the query in the header search** (WM-18's
  header item, extended here).
- **Tests:** web unit (every vector; completion at every cursor case); end-to-end desktop and phone (a query with a
  hub part and a sealed part, the count of searched tasks, a saved shared filter on a second account).

### WM-12 – Report projections and routes

- **Scope:** ADR-906 §7 items 1 and 2: the two projections written with the audit rows whatever the switch says,
  their rebuilders (also over the rows from before the package), the four routes of the five reports (burndown and
  burnup in one answer, velocity, cumulative flow, created against resolved) with the units points,
  count and time, **the figure of each report as a field of its answer** (`remaining`, `completed` and `scope`
  of the sprint report, `average`, `open` of the flow, `totals.net` of created against resolved; ADR-906 §7 item
  2), the commands `report …`. Sprint health is not part of it (WM-07). **The sources:** `task.create`, `task.fields`
  (status, sprint, topic, points, `estimate_seconds`, `remaining_seconds`), `task.close`, `task.worklog` and
  `task.worklog_void` (their `remaining_before` and `remaining_after`), `sprint.start`, `sprint.complete`.
  **`seconds_delta` follows the remaining estimate** (`remaining_seconds`, the original estimate while none is set,
  0 once the task is completed); the original estimate is no series. **Which rows a reader counts:** the rows of the
  workgroups the caller reads (`wg_id` of the row; a task's workgroup never changes).
- **Tests:** hub (rebuild equals incremental for a scripted history; each report against a hand-computed sprint with
  scope changes, reopenings and a time zone east and west of UTC; the burndown in time after work was logged, a log
  voided, the remaining estimate set by hand and a task without a remaining estimate;
  bounds; a reader of some workgroups only); contract;
  agent tool.

### WM-13 – Reports in the web client

- **Scope:** the entry "Reports" of a project's views; `…/reports` with one figure per report – five: burndown, burnup, velocity, cumulative flow, created against
  resolved, each the link to its report and each a field of the hub's answer shown as answered (ADR-906 §7 item
  2), none derived from a series in the client – and `…/reports/:report` with the chart (the existing chart
  wrapper), its data table behind a disclosure (ten rows and "Show all {n}") and the sprint or range picker; no
  page of sprint health (its place is the board's summary); with several boards the board of `?board=`, else the
  first by position, its active sprint, else its last closed one, else "No sprint yet"; the view type
  `work.reports`.
- **Tests:** web unit; end-to-end desktop and phone (a burndown of a sprint in progress, a velocity of three sprints,
  keyboard and data-table access to the chart).

### WM-14 – Automation rules at the hub

- **Scope:** ADR-906 §8: rules (a new rule names its `topic_id` or null once; enable, disable, archive and
  unarchive), events, the job `work.automation`, runs, offers, the triggers (subscribers of the
  hub's signals; `due.reached` on the UTC day: this package makes WM-09's job `work.due` write one
  `automation_event` row for every open task that is due on the current UTC day, whether it has an assignee or
  not, at most one per task and UTC day by the unique index `automation_event_due_once` – the record of "once"
  for the trigger, which no notification row is), the actions (what the hub does as a consequence of a rule's change,
  such as sub-tasks following their parent's sprint, under the author's rights and with the run in each audit
  row), the throttle by triggering events (a sprint trigger is one event and runs once per task of the sprint), **the rights of a rule** (it acts with the rights of its author `updated_by`, checked
  at every run; `not_permitted` where the author may not write the task or is no active admin any more), the run
  lists, which neither list nor count runs on tasks the caller does not read (a run carries the `topic_id` of its
  rule, set at the insert, so the list with `?topic=` reads the index `automation_run_topic` without a join, the
  list of the organization `automation_run_org`, and the rules list `automation_rule_org`), the rule named in `task history` of
  the agent tool, loop protection, the hub's disabling of a failing rule,
  **the actor kind `automation` with `on_behalf_of`** – added to `ACTOR_KINDS` and to `AGENT_ACTORS` of
  `src/agent_hub/audit/chain.py` (its row check, line 193, refuses `on_behalf_of` for every kind outside
  `AGENT_ACTORS`), to the `actor_kind` enums of `contracts/api/org-audit.response.json`,
  `contracts/api/me-audit.response.json` and `list_audit` in `contracts/mcp/objects.json`, to the CHECK of
  `hub.audit.actor_kind`; in the agent tool `src/agent_platform/taskhistory.py` gets a branch of its own for the
  kind – the entry of a rule's row keeps the shape `audit_actor` gives an agent's row for its person: `actor` is
  the name of the person of `on_behalf_of` (the rule's author), so ADR-455 §1's "`actor` is the name of the
  person" holds, and the entry identifies the rule and the run by keys this package names and writes into
  ADR-906 §8 item 6, agent-parity.md and the status note of ADR-455 (rule 16); the entries of its own actions `task.offer` and
  `task.offer_answer`; the rows of a rule for the kinds of row the reader shows when this package merges
  (`task.fields`, `task.close`, and a kind WM-25 has added by then – else WM-25 covers it, rule 16) – **without** adding
  `automation` to its tuple `AGENT_ACTORS` (line 56), because that tuple also sets `by_agent` (line 141) and a
  rule is no agent: `by_agent` stays false for a rule's row; `src/agent_platform/inbox.py` has the same tuple for
  what agents did for a person and is not changed; the web's words for the kind are WM-15's –, **the audit detail property
  `rule_run`** (the run's ID, added to the closed contracts `contracts/audit/task.fields.json`, `task.close.json`,
  `task.watch.json` and `task.offer.json`, with the regenerated `src/agent_hub/audit/detail_schemas.py`; rule 11),
  **a rule that completes a task closes it** (ADR-906 §8 item 6: the action `transition` into a `completed`
  status runs through `agent_hub.tasks.fields.update` and so sets the close state, stops the task's live sessions
  – `session.stopping` / `session.stopped` with the rule as actor, their contracts unchanged – and writes
  `task.close`; this package adds the value `rule` to the `by` enum of `contracts/audit/task.close.json` and makes
  `fields.update` map `by` instead of the literal `"user"` of line 130 – `rule` for the actor kind `automation`,
  `user` for every other actor as on the base (an agent's edit through the fields route stays `user`; `agent`
  keeps meaning a booking through `task.complete`); `task_transition.by_id` of a rule's close holds the rule ID
  (`_write_state` stores the actor's ID) and `session_transition.reported_by` stays NULL (set for a device
  only): this package checks every reader of `task_transition.by_id` that expects a person – on the base
  `closed_rule` of `src/agent_hub/notifications/rules.py`, line 530, which with a rule ID leaves nobody out, as
  ADR-906 §9 item 2 wants for a rule's change – and tests it; the column
  `task.completed_by` stores `system` for a rule, the existing answer of `completed_by()` for an actor kind it
  does not list, so no value is added there; a transition out of
  `completed` reopens without an agent and writes `task.fields` alone), **the sprint action on a sub-task or an
  epic** (`skipped` with `subtask_sprint` / `epic_sprint`, the run `done`), **the rule of a throttled run** (the organization's throttle records one run
  `throttled` with `error_code` `org_throttle` for the oldest enabled rule the event matches, so `rule_id` is
  never empty), **an offer ended by a start** (when an agent starts on the task, the hub answers the open offer
  `started` with `answered_by` = the person of the starting prompt – for an agent's prompt the person it acts on
  behalf of – and writes `task.offer_answer`; this also happens while the switch is off, when no new offer is
  written), the handler for a status that goes (the rule is disabled with
  `reason: status_gone`, its author notified), the sprint of `set_field` as `active` or `next` of one named board,
  conditions stored as trees and written as queries by the agent tool, **a rule names no task** (a condition over
  a field or function marked as naming a task – `parent`, `epic`, `key`, `childrenOf()`, `linkedTasks()`, except
  `parent IS [NOT] EMPTY` – and `set_field` on the parent are refused on saving; a run records per action only
  statuses, users and sprints), the kind `automation.profile` (name 1–60 characters on one line, description at
  most 500), the
  notifications
  `task.agent_offer` and `automation.notice` through WM-16a's function, the commands.
- **Tests:** hub (WM-HUB-automation: every trigger, condition and action; the three template rules end to end at the
  hub; a rule on a task its author may not write changes nothing and is recorded `not_permitted`; a rule whose
  author lost the admin role; a named recipient who does not read the task gets nothing; the run lists as a caller
  who reads only some tasks; depth, the same-rule guard, both throttles counted in events, a rule on
  `sprint.completed` of a sprint with 1 000 tasks reaching every task, a rule that sets a parent's sprint with
  sub-tasks its author may and may not write, a rule archived and unarchived, a rule with each task-naming field
  refused, a scan of every stored rule and run for a task ID other than the run's `task_id`, the 20 failures;
  `due.reached` for a task with and without an assignee, once per task and UTC day over several passes of the
  job `work.due` and a restart; **a rule that completes a task** – both completing templates: the task is closed, its live
  session is stopped, the rows `task.fields`, `task.close` (`by: "rule"`, `rule_run`) and `session.stopping` carry
  the rule as actor and pass the closed contracts, `by` is `user` for a person's and for an agent's edit through
  the fields route, the `task_transition` row of a rule's close holds the rule ID and the notification of the
  close reaches owner and assignee, and a rule that reopens a task writes `task.fields` alone;
  `set_field` of a sprint on a sub-task and on an epic (`skipped`, the run `done`, not counted as a failure); an
  offer ended by a start with its audit row, by a person's prompt, by an agent's prompt for a person, and with the
  switch off; an audit row of a rule accepted by the chain's
  row check with `on_behalf_of` and `rule_run`, and read through the organization's audit route, the caller's own
  and `list_audit`; the rule a throttled run of the organization's throttle names;
  the job after a restart with open events; WM-HUB-rights, WM-HUB-nodelete); contract; agent tool (among its
  tests: `task history` for a rule's rows of the kinds its reader shows when this package merges –
  `task.fields`, `task.close` with `by: "rule"`, and this package's `task.offer` and `task.offer_answer`: each
  entry has `actor_kind` `automation`, `actor` the author's name, `by_agent` false and identifies the rule and
  the run, and an entry of any other row does not; a refusal of the hub is reported as `hub_refused` with
  `hub_error`, with the parts of `detail` this package's commands lift, rule 16).

### WM-15 – Automation in the web client

- **Scope:** the rules of a project at `…/settings/automation` and `…/automation/all`, the rules of the
  organization at `/o/:org/automation` and `…/all`, the rule dialog trigger → condition → action with the templates
  and the line whose rights the rule acts with, the runs at `…/automation/runs` and `…/runs/all` of each, the runs
  of a task as entries of its History tab and the mark of the rule on a history entry whose audit row has the
  actor kind `automation` (the catalog key `audit.actor.automation` in both catalogs, which
  `web/src/ui/screens/audit/AuditView.tsx` reads as `audit.actor.<kind>` – without it the audit page shows a raw
  key for a rule's row; a branch of its own for the kind in `web/src/core/tasks/history.ts` – beside its
  `AGENT_KINDS`, line 140, to which the kind is not added – and in `who` of
  `web/src/ui/task-tabs/history/HistoryTab.tsx`, line 149: the author is named from `on_behalf_of`, the entry is
  marked as a rule's and not as an agent's – the wording is this package's, rule 16 –; the same mark on the
  existing history entry of `task.close` when a rule completed the task, `by: "rule"`; a rule's row of a kind
  WM-25 has added to the History tab by the time this package merges, else WM-25 covers it, rule 16), the history entries of an offer (`task.offer`, `task.offer_answer`), the offer on the
  task page, the sentences of the notifications `task.agent_offer` and
  `automation.notice`, the navigation entry "Automation", the archived rules with "Restore", the rules that need attention (`status_gone`), the view type `work.automation`; each route in
  the one-place check.
- **Tests:** web unit (the History tab with a rule's rows of the kinds it shows when this package merges –
  `task.fields`, `task.close` with `by: "rule"`, and the `task.offer` and `task.offer_answer` entries this
  package builds, each with the actor kind `automation` – shows the rule and its author and marks the entry as
  a rule's, never as an agent's; the audit page names the
  actor of such a row in words, `audit.actor.automation`, and keeps showing the action as its code, as it does
  for every action, `web/src/ui/screens/audit/AuditView.tsx`, lines 379–380); end-to-end desktop
  and phone (a template rule set up and seen running; an offer accepted; a run `not_permitted` shown with its
  sentence).

### WM-16a – Watchers, notifications and mentions at the hub

- **Scope:** ADR-906 §9 items 1–4: `task_watcher`, `task_mention`, their routes (the watcher list paged),
  automatic watching (only while the switch is on: with it off no watcher row is written; every watcher row,
  also an automatic one, has its audit row `task.watch` with `source` and `user_id`, the watcher – the row's actor
  is whoever caused it, so without `user_id` no reader could say who watches; `task.unwatch` carries `user_id`
  too –, contracts `contracts/audit/task.watch.json` and `task.unwatch.json`, every property a scalar, rule 11),
  `work_notifications`
  with one key per new kind (`rule` for `automation.notice`),
  mentions in the texts of one task only (its prompts and task-level whiteboard entries; no mentions on the
  whiteboards of a workgroup or the organization), `watching` in `task_reader` and `watchers` in `task_row`, its
  query fields (`watcher`, `watchedByMe()`), the one
  function that writes a notification about a task (only for a recipient who reads it, never for the actor, no
  second unread one), the kinds `task.assigned`, `task.status`, `task.changed` and `task.mentioned`, every kind of
  §8 and §9 in the check constraint, the preferences, the commands. The kinds `sprint.state`, `task.due`,
  `task.agent_offer` and `automation.notice` are written by WM-07, WM-09 and WM-14 through that function.
- **Tests:** hub (WM-HUB-watch: who is notified of what and who is not, the acting person, an unread one coalesced,
  preferences, a watcher or assignee who does not read the task, a mention of a reader and of a non-reader,
  repeated; WM-HUB-rights, WM-HUB-nodelete); contract; agent tool.

### WM-16b – Time logging and estimates at the hub

- **Scope:** ADR-906 §9 items 5–7: `work_log` and its routes (the paged list; `replaces_id` as the edit of a log;
  the void with an optional `remaining_seconds`), the two estimate columns through the fields route, the values
  `estimate` and `remaining` of the task list's `order` (`task list --order estimate|remaining`; sorted over the
  rows of one workgroup without an index of their own, as the base's `order=urgency` is), the
  kind `task.worklog`, `time` on the task row and `time_children` in `task_reader`, the audit rows `task.worklog` and
  `task.worklog_void` with the log's `log_id` and `seconds` and the remaining estimate before and after (all
  scalars, rule 11), its query fields, the commands (`task log-work
  … [--for] [--replaces]`, `task worklogs --task [--void ID [--remaining]]`).
- **Tests:** hub (WM-HUB-time: a voided and replaced log, each `adjust`, a void that sets the remaining estimate,
  sums on a parent over its children, another person's log; WM-HUB-nodelete, WM-HUB-causes); contract; agent tool.

### WM-17 – Watchers, notifications, mentions and time tracking in the web client

- **Scope:** the watch control with the count and the first ten watchers and their full list on the sub-page
  `/o/:org/t/:task/watchers`; the work logs of a task on the sub-page `/o/:org/t/:task/worklogs` (the list, "Log
  work", "Edit" – a new log that replaces the old – and "Remove" – a void, with the remaining estimate –, for one's
  own logs and for an admin), both in the one-place check; the sentences of the notification kinds `task.assigned`,
  `task.status`, `task.changed` and `task.mentioned` (the others come with the packages of their data: `sprint.state`
  WM-21, `task.due` WM-22, `task.agent_offer` and `automation.notice` WM-15; WM-17 also builds the one neutral sentence, "{key} changed" or without a
  task "Something changed", that a kind of ADR-906 shows until the package with its own sentence is merged, so no
  order of merges leaves a notification without words), the preferences – a switch per kind
  of `work_notifications` – in
  "Preferences", the mention picker in the chat composer and the whiteboard, "Log work" and the time-tracking block of
  the detail column.
- **Tests:** web unit; end-to-end desktop and phone (a mention notifies a second account; work logged and the
  remaining estimate lowered; a log edited and removed on its sub-page; a task with thirty watchers shows ten and
  the sub-page).

### WM-18 – Navigation, projects, search and "Create"

- **Scope:** ADR-906 §10 items 1–4: **the projects pages from one hub source**, the list of the topics'
  configuration (`GET /v1/orgs/{org}/topics/work`, WM-02): `/o/:org/p` shows the number of projects (the list's
  `total`) and its first ten rows (`limit=10`) in the hub's order, the newest project first, each with the hub's
  `open_tasks`; `/o/:org/p/all` pages the same list, the next page with "Load more" (06-web.md §12.4); a project
  without a task the person reads is listed like every other; the counts route is not read for these pages; **the shell of a project, not its views:** the discovered list of
  a project's views (`web/src/core/work/projectViews.ts`, empty when this package is merged; Board, Backlog,
  Timeline, Reports and Settings each add their entry with their page), the third level
  in the sidebar and the page bar built from that list, and `/o/:org/p/:topic`, which leads to the first view of
  the list and, while the list is empty, to the task overview filtered by the topic – with the address parameter `?topic=<id>` this package adds to the
  overview, whose filters are not in the address today –, so no entry and no address
  of this package leads to a page that does not exist; the header search and "Create" as header items without
  key bindings (the keys `/` and `c` are bound by WM-23, the one owner of every binding); the header search (key jump, title search; a query once WM-11 is merged) and
  "Create" with the capture form as dialog and sheet, extended by type and parent (WM-21 adds sprint and points to
  it, WM-22 the dates), the routing table, the one-place
  check, the view type `work.projects`. **The word:** every text for a project comes from the catalog keys `work.project.*`, which read "Thema /
  Topic" until decision D-906-1; no "Projekt / Project" is written into a catalog, a test or an address by this
  package, so the decision is one change of catalog entries.
- **Tests:** web unit (the project address with no view, with one, with all); end-to-end desktop and phone (create
  an epic, a story below it and a sub-task from three
  different pages; jump to a key; a project opened while no view page exists shows the filtered task overview and
  no dead entry).

### WM-19 – Project settings, the workflow editor, the resolutions, the organization's issue types

- **Scope:** the entry "Settings" of a project's views; `…/settings` – one version: six lines, each a value and a
  link: the key (its link opens the dialog "Key of this project", the one web place to start the keys and to set
  or rename the prefix), the workflow in use and a pending change of it (from the hub's
  read of the topic's configuration), the types offered, the boards, the rules of the project (to WM-15's
  `…/settings/automation`; the line appears with that page), the fields of the topic (the existing dialog);
  `…/settings/types` and `…/settings/types/all` (which types the project offers); **the boards of the project**:
  `…/settings/boards` (the live boards, at most ten, "Create board"; the computed default board as the one row
  while none is stored), `…/settings/boards/all` (every board, archived ones with "Restore") and
  `…/settings/boards/:board` (one board, named in the path: columns, status map, limits, swimlane,
  estimate, mode, quick filters edited with WM-11's query field and which are pinned, the notice of statuses in no
  column, the sentence for a mode change the hub refuses while the board has sprints, "Archive board" with WM-07's refusal while a sprint is active; an archived column is not listed and not
  restored – archiving a column is final), the
  workflow dialogs that follow the hub's rules (a new workflow starts with its three default statuses, which can
  be renamed but not archived or changed to another; an archived status always asks "move tasks to"; a workflow
  change asks for the mapping of every non-default status of the old workflow and shows where the default
  statuses go), the archived workflows, resolutions and own types with "Restore",
  the navigation entries "Workflows" and "Issue types", the view type `work.settings`,
  `/o/:org/workflows`, `…/all`,
  **the numbers of these pages as hub fields** – on a workflow's page `live_statuses` and `live_transitions` of
  its read and, as "projects that use it", the `total` of the list of the topics' configuration with
  `?workflow=<id>` (WM-02); on the project's types page `offered` and `hidden` (WM-03), on its boards page `live`
  and `archived` (WM-05), on its settings page `offered`, `live` and the `total` of the rules list with `?topic=`
  (the last with WM-15's line); no page counts a part of a list, and a full list of these objects offers the hub
  order and the sort by name only –,
  **one workflow as a calm page** – `/o/:org/workflows/:workflow` (summary; the first ten statuses and the first
  ten transitions, each with "Show all {n}", in the hub order of the read) with its two full-list sub-pages
  `…/:workflow/statuses` (up to 30 live, by category, with the editing, archive with `move_to` and restore
  behind the filter "Archived") and `…/:workflow/transitions` (up to 200 live as a
  table with search and filters, with conditions, archive and restore behind the filter "Archived"; both lists
  come whole with the read of the workflow, at most 100 statuses and 400 transitions stored, live and archived
  together, and the resolutions page reads its list in one request with `limit=100`, at most 100 stored; a restore the
  hub refuses because a live transition exists for the same pair, `transition_exists`, says so and offers that
  one) –, **the types offered as a calm page** (`…/settings/types` with ten
  rows and `…/settings/types/all`), **one board's settings within their bounds** (`…/settings/boards/:board`: at
  most ten live columns and ten quick
  filters, so two lists of at most ten rows and no sub-page; the status map is edited in a column's dialog) and
  `/o/:org/workflows/resolutions` (the resolutions of the organization: add, rename, order,
  archive, restore), the dialog that assigns a workflow with its mapping, `/o/:org/issue-types` and `…/all` (the one
  place where the organization's own types are created and edited); each route in the one-place check, the three
  organization pages as pages of the category "Organization".
- **Tests:** web unit; end-to-end desktop and phone (a workflow with a fourth status and a condition built, assigned
  with a mapping, a board column mapped to it; the volume suite's calm check on a workflow with 30 statuses and 200
  transitions, a project with 105 types – the bound of a topic's type list, hidden and archived own types
  included, all of them on `…/settings/types/all` – and a board with ten columns and ten quick filters, without
  an allow-list entry).

### WM-20 – Status board

- **Scope:** ADR-906 §3 in the web client: the entry "Board" of a project's views (from its merge on
  `/o/:org/p/:topic` leads here); `…/board` (summary, columns with ten cards, "Show all", swimlanes as
  closed disclosures – the view's first ten lanes in the hub order, "Show all {n}" with the hub's `lanes_total` –
  and `…/board/lanes`, the full list from the paged lanes route in the same order; every count, the mark of a
  column over its limit and the lane counts are the hub's fields, and the reader of a card is read again on a
  frame of its task or of a child before its progress is shown again (the re-read of WM-06), WIP marks, the board switch, the cards as the extended
  `TaskBoardCard`, the notice of statuses in no column with its link, like "Configure board", to WM-19's `…/settings/boards/:board` of the board shown, and the attention
  state of a quick filter that does not resolve), `…/board/:column`, the view type `work.board`, the label "Situations" / "Situationen" of the task overview's
  board mode in both catalogs (its code `board` in saved views stays), the
  filter bar of §3 item 8a (the search and the pinned quick filters visible, never more than three controls with
  the sprint choice WM-21 adds; everything else behind "More filters" with its count, chips, "Reset", the state in
  the address), drag between columns with dimmed targets and drop zones per status as one request of the fields
  route, reorder, the keyboard drag and "Move to …", the phone layout with one column.
- **Tests:** web unit; end-to-end desktop and phone (cards moved through a custom workflow by pointer, by keyboard
  and by the menu; a refused drop; a column over its limit; a board with ten quick filters shows three controls and
  the rest behind "More filters"; a card of a parent whose child a second account completes shows the hub's new
  progress, never the one read before; the volume suite's calm check with 500 cards and with thirty swimlanes –
  ten on the board, "Show all 30" and all thirty on `…/board/lanes`).

### WM-21 – Backlog and sprints

- **Scope:** the entry "Backlog" of a project's views; `…/backlog` and `…/backlog/all`: ranking and planning by drag (the fields route, one request per task),
  creating, editing, starting, completing and archiving a sprint with the dialogs (goal, dates, where open tasks go,
  and after completing or archiving the hub's numbers `moved`, `to_backlog` and `left`), the full list of a board's sprints on the sub-page `…/backlog/sprints` (future, active, closed and archived, with
  the filter by state and "Restore" on an archived one), "Set points" as the control that lifts a blocked
  transition, the sentence of the notification `sprint.state`, the view type
  `work.backlog`, the estimate on the rows and its sums in the board's unit (points, time or count, as the hub
  answers it; the page adds up nothing; "sprints planned" is the hub's `sprints_planned`), the reader of a row read again on a frame of its task or of a child
  (the re-read of WM-06), the point sums in the children progress of the task page, the sprint choice and the
  sprint and estimate figures of the board (WM-20's page), **sprint and points in the detail column of the task page**
  (WM-08's column; a sub-task shows its sprint without a control, an epic none – ADR-906 §4 item 2) and in the
  "Create" form (no sprint field for a sub-task or an epic).
- **Tests:** web unit; end-to-end desktop and phone (plan a sprint from the backlog, start it, complete it with open
  tasks).

### WM-22 – Timeline

- **Scope:** the entry "Timeline" of a project's views; `…/timeline` and `…/timeline/all`: epics with their children, bars from the hub's spans, dependency
  arrows with the late mark, drag and keyboard editing of dates, zoom and paging of the window, "Set the due date"
  as the control that lifts a blocked transition, the sentence of the
  notification `task.due` (with the date, never "today"), the view type
  `work.timeline`; **start and due date
  in the detail column of the task page** (WM-08's column, with the overdue mark) and in the "Create" form. **The
  overdue mark is the hub's `overdue` of the task's reader** (ADR-906 §5 item 1): this package shows the mark
  from the field – on the timeline, in the detail column and wherever a row shows the due date – and compares no
  date with its clock; `tz` is sent by the read helper of the readers (WM-06, its entry by WM-09), not by this
  package, and the timeline's readers are read again after a frame through that helper.
- **Tests:** web unit (the mark follows `overdue` whatever the browser's clock says); end-to-end
  desktop and phone (epics seen on the timeline, a bar moved, a late dependency marked, a task whose due date a
  second account moves into the past shows the mark from the hub's answer; no sideways scroll of the document).

### WM-23 – Keyboard shortcuts, command palette, bulk edit

- **Scope:** ADR-906 §10 items 8–10: the shortcut registry with every binding – `/` and `c` for WM-18's header
  items included; no key is bound outside it – and its help, the setting `shortcuts`, the command
  palette, bulk edit without a bulk route – **one list of changes in both clients: status, assignee, sprint,
  urgency, parent, points, labels (add, remove), a custom field of the tasks' topic, watch** – the checkboxes and
  the bulk bar of the table and the backlog list and
  the command `task bulk` (`--status --assignee --sprint --urgency --parent --points --label-add --label-remove
  --field NAME=VALUE --watch`) send the existing request of each change once per task, one at a time, wait out the
  hub's rate limit and report a result per task – in `task bulk` one entry per task in its JSON object, with the
  hub's code and the lifted parts of a refusal's `detail` for a refused one (agent-parity.md, "Refusals a
  command opens"; the field names are this package's, rule 16).
- **Tests:** hub (the setting); web unit; end-to-end (each shortcut, none while typing, switched off; a bulk status
  change of ten tasks of which the hub refuses one, the result per task; a bulk sprint over a story and its
  sub-task: the story is planned, the sub-task's result is the hub's refusal and it follows its parent; stopped
  between two tasks); agent tool
  (`task bulk` against the hub double: the requests it sends, a refusal, a rate limit).

### WM-24 – Dashboards and gadgets

- **Scope:** ADR-906 §7 item 3: the kind `dashboard.profile` – its hub part is the entry of the kind in the hub's
  list of allowed kinds with its scope and right, gated by the switch, and the contract `events/dashboard.profile.json`;
  no table and no route –, the navigation entry "Dashboards" (in WM-18's tree), the bounds the clients keep
  because the body is sealed (50 live dashboards per person, counted by the writing client; six figures and ten
  panels and a gadget's own query of at most 2 000 characters in the schema of the body, under which the largest
  body stays below the event limit, ADR-906 §1, Bounds; the schema also carries what each gadget type needs – a `topic_id` and a
  `range` (`{days}` or `{from, to}`) for `created_resolved_net` and for the `flow` and `created-resolved` report
  panels, a `board_id` and `sprint` for the sprint gadgets and the sprint reports, ADR-906 §7 item 3), the view type `work.dashboard`, `/o/:org/dashboards`, `…/all` and one dashboard as a
  calm page: at most six figure gadgets as its summary (each a value of the hub – the count route's `total`, the
  fields of `sprint_health`, `totals.net` of created against resolved –; a query with a client rest is
  refused as a figure), **the pie from the hub's groups** (the first ten `groups`, `groups_rest` as "Other",
  `groups_total`; only a pie by a sealed field counts opened values in the client, and the number of dashboards
  is the number of opened profiles – cases of D-906-11) and at most ten panel gadgets as one-line rows with closed disclosures (`?open=`); a gadget
  is a link to, or the overview level of, the one place of what it shows – the task overview with a filter (filter
  results, a pie by a field), one of the five reports (its chart), or for sprint health the summary of the
  sprint's board (WM-20); that a panel may be such an overview level is the open decision D-906-3 for all four
  kinds of panel alike (option (a), designed so; with option (b) every panel becomes a figure with a link); add,
  configure, move and remove a gadget, share; the commands `dashboard …`; the label of Home's link "Dashboard of all
  tasks" becomes "All tasks" in both catalogs, so "Dashboard" names one thing.
- **Tests:** hub (the kind accepted with the switch on, refused with it off and from a non-member); contract; web
  unit; end-to-end desktop and phone (a dashboard with the four gadgets of the order:
  "Assigned to me" as a figure, filter results, a pie and sprint health as panels, and a report's chart as the
  fourth kind of panel; a dashboard with six figures and
  ten panels passes C2 and C14 at both sizes with nothing opened); agent tool.

### WM-25 – Tickets keep working with the new fields

- **Scope:** the table's columns, sort and filters for type, key, parent, sprint, points, dates, estimates and the
  status name, drawn with the kit's type icon, key link and lozenge (WM-06; the filter `parent` itself comes with
  WM-08); grouping by type, sprint, epic and status name; **the count of a group by a hub value is the hub's** – this package takes it from the counts route the page already uses for its total (the organization's, or `GET /v1/me/tasks/counts` over several organizations or several chosen workgroups, as `web/src/core/tasks/counts.ts` chooses), with `group_by` under the table's hub filters, for any choice of organizations and workgroups: the first page of `groups` with `limit=200` read with the counters, and for a shown group that is not on it one counts request with that group's leaf added to `where` (the leaf the table "The groups of `group_by`" of 03-api.md §4.18 names for the group's key), whose `total` is the count, made while the group's header is rendered in the window of the table or list – at most 20 such requests per occasion on which the counters are read, the headers in the window first, a header beyond that loading until a later occasion –; no further page of `groups` is read, a count shows as loading until its answer is there, and the group counts are read again on the occasions the page's counters are (the base's `TaskCounters.tsx`: a change of scope, filter, the loaded rows' signature, an attention record or the round of the live channel); nothing the base table shows is removed –, for its four new groups (`type`, `sprint`, `epic`, `status`) and for the base's groups by a hub value it touches with them (topic → `project`, status → `statusCategory`, urgency → `priority`, person → `assignee`), which the base counts over the loaded rows today (ADR-455 §5a); only a group by a label or a custom field, and every group while a filter or search over a sealed value is active, is counted over the loaded rows as today (the sealed-only case of D-906-11); **a column sort by a hub value is a request** with the task list's `order` and `direction` (the columns the table "The values of `order`" of 03-api.md §4.18 names; the key by `order=key` while one project with started keys is filtered and not sortable otherwise), and only a sort by a sealed value (title, GitHub organisation and repository, labels, a custom field) or a sealed name (person, topic, workgroup, parent, sprint) sorts loaded rows; **the base texts this changes** – 06-web.md §5.1a ("The groups are formed in the browser over every loaded row and count all of them"; "Activity, creation and urgency descending are hub orders; every other order sorts the loaded rows") and ADR-455 §5 ("every other column sorts the loaded rows") and §5a ("the count is the count of loaded rows") – are turned by this package (rule 10), as their planned notes say; the reader of a row of the table and the list read again on a frame of its task or of a child, where the row shows a per-reader figure (the re-read of WM-06); the history entries of the new fields (old → new, from the audit
  rows `task.fields`, `task.rank`, `task.key`, `task.worklog`, `task.worklog_void`, `task.watch`, `task.unwatch`
  and `task.mention` – in the web's History tab and in `task history` of the agent tool, each by the existing
  rules of its reader; the entry field names are this package's to settle and to write into ADR-906 and
  agent-parity.md (rule 16); a value that cannot be opened is shown as locked, as ADR-455 §1 says. The mark of a
  rule's change, the runs and the entries of an offer are WM-15's (web) and WM-14's (tool); **a rule's row of a
  kind this package adds** – a rule's `task.watch` – is decided per reader: in `task history` this package
  builds and tests it when WM-14 is merged before it, else WM-14 does; in the History tab this package builds
  and tests it when WM-15 is merged before it, else WM-15 does (rule 16)); `task import` and `task list|show|overview` with the new columns; **saved views that name the new columns and groups** – this package extends the contract `contracts/events/objects.json` (`view_column`, `view_group_by` and `view_group_key` gain exactly the values of ADR-906 §6 item 6; `view_filters` and the rest of `body_view_profile` unchanged) with both clients' copies of it (`web/src/core/tasks/viewcheck.ts`, `src/agent_platform/viewcheck.py`, and the tool's `COLUMNS` and `GROUP_RE` of `src/agent_platform/taskviews.py`) and the tool's options for every new value (`--columns`, `--sort`, `--group-by` of `task view save` and of `task list|overview`, agent-parity.md); the group by `epic` reads `task_row.epic_id` (WM-03; the same value as the board's epic lane and the timeline), the group by `workflow_status` has the status ID or, for a default status, the category code as its key; a filter over a new field is a saved filter (WM-11), never a view: saving a view while such a table filter is active saves the view without it, the web's save dialog says so and offers to keep it as a saved filter, and `task view save` answers the filters it left out and names `task filter save`. **Known consequence** (ADR-906 §6 item 6): a client older than this package does not write such a view over, the older web client applies it without the new values, and the older agent tool does not list a version that names a new column or sorts by one.
- **Tests:** web unit (the grouped table's counts, WM-WEB-unit: the count of a group by a hub value is the hub's,
  from the counts route the page uses for its total – the organization's for one organization, the me route for
  several organizations and for several chosen workgroups –, and the client adds no counts of several answers;
  with more groups than the first page of 200 holds, a shown group beyond it gets its count from one request
  with its leaf in `where`, made while its header is rendered in the window, loading until then, no second page
  of `groups` is read, and with thirty such groups in the window one read of the counters makes twenty of
  these requests and the next the other ten; a group by status with a default status and one under the
  built-in workflow is counted by the leaf `{status, =, <category code>}`; the key column is sortable only while one project with started keys is filtered); end-to-end (an existing saved view and an import file from before the feature behave
  unchanged; a file with the new columns imports; the History tab with a row of each action listed in the scope;
  a view with a new column and a new group saved and read back); contract (`view.profile` bodies with each new
  value, and old bodies unchanged); **a client from before**, each asserted as its code behaves – the
  previous release's web reader (`parseView`, `parseSort`) against a view with a new column, a sort by it and a
  new group: the view is listed and applied without them (the default sort, no groups), and a change of it is
  refused with `view_locked`; the previous release's tool reader (`stored_view`, `newest_views`) against the
  same view: a version with a new column or a sort by one is not listed, the owner's previous fitting version is
  listed marked `locked`, a view first saved with a new column is not listed at all, a version whose only new
  value is its `group_by` is listed without grouping and `locked`, and every change is refused with
  `view_locked`; in both, a view without a new value is read and written as before, and no stored version is
  lost; saving a view with an active table filter over a new field (the view without it, the notice, the offer
  of a saved filter);
  agent tool (import dry run, apply, re-run; `task history` with a row of each action listed in the scope).

### WM-26 – Acceptance

- **Scope:** one Playwright test per flow of E-76, each at the desktop and the phone size, each with its screenshots
  in both themes: (1) create an epic with stories and sub-tasks; (2) plan a sprint from the backlog; (3) start it;
  (4) move cards on the board through a custom workflow; (5) see the burndown; (6) find tasks with a query; (7) see
  the epics on the timeline; (8) set up one automation rule and see it run. A ninth test runs an existing
  organization's data from before the feature (tasks, a saved view, an import file) through the switched-on client
  unchanged. **The readers on every route:** with every package merged, the test of the reader parameter runs
  over every route that answers `reader` or `readers` (`tz`, `overdue`; WM-HUB-timeline), and every page that
  shows a per-reader figure passes WM-WEB-reader. **Completeness of rule 16** (WM-E2E-complete): with every package merged, a test writes one
  row of every `task.*` action of ADR-906 §11 and of every actor kind, `automation` included – also a rule's row
  of every kind – and finds an entry for each in the History tab and in `task history`, and the actor of each row
  in words on the audit page; and it meets every refusal of the list "Refusals a command opens" through every
  command that can meet it and finds its part lifted – a reason, the failed conditions, the allowed transitions,
  the stored version, the quota, the pointers. It does not ask the audit page for a word of an action (that page shows
  the action code, `web/src/ui/screens/audit/AuditView.tsx`, unchanged by this project), nor the History tab or
  `task history` for the configuration actions (they read `task.*` only). The package marks the specification sections as built, sets rule E-76 to built and removes its row of
  open deviations.
- **Tests:** `web/e2e/work/acceptance-0N-<slug>.spec.ts`; the agent tool's twin of each flow as one scripted test
  against the real hub (parity).

## 4. Database changes

Every table is in the schema `hub`. "PK" names the primary key. Times are `timestamptz`, IDs `uuid`; an
organization, user or topic ID has no foreign key (an organization and a user as on `hub.task`; a topic is the `ref`
of an event). "Change" is one of: new table, new column, new index, new constraint, new trigger, changed constraint,
backfill. Every `id` is a UUIDv7 (02-data-model.md): chosen by the client where a route names it, otherwise made by
the hub's code (`agent_hub.crypto.ids.uuid7`, as the base's writers do); no `id` column has a default.

**Every paged list of 03-api.md §4.18 reads its order and its `total` from an index, or is bounded.** By an index
of the tables below: the workflows (`workflow_org`), the topics' configuration (`event_topic`; with `?workflow=`
`topic_workflow_use`), the boards of a topic (`board_topic`), the cards of a column and the epics of the timeline
(`task_topic_rank`; the children of an epic `task_parent`, at most 500), the lists of the backlog (`task_sprint`,
`task_topic_rank`), the sprints of a board (`sprint_board`), the rules (`automation_rule_org`), the runs
(`automation_run_rule`, `automation_run_topic`, `automation_run_org`, `automation_run_task`), the work logs
(`work_log_task`). Bounded by their stored bound, so read and counted whole: the resolutions (100; `resolution_org`
gives the order), the own issue types (100), the open watchers of a task (200). The lanes of a board and the groups
of the counts route are aggregates, which no index orders: each request groups the tasks its filters select – the
tasks of one topic through `task_topic_rank`, or the tasks of the readable workgroups as the base's counts route
reads them – in one statement under the statement timeout of 5 s, which ADR-906 §6, Bounds, gives to every
request with `where` or `group_by` and to the lanes request (03-api.md §4.18); the base's counts request without
either is unchanged. Two lists are filtered beyond their index and stay sound: the rules list with `?topic=`
filters the range of `automation_rule_org`, and an organization holds at most 200 live rules (ADR-906 §8, Bounds;
archived ones are read page by page in the index order); the run lists leave out the runs on tasks the caller
does not read while they read their index in its order, so a page is filled by reading on in that order.

**Storage.** Below each package's table stands the place of every one of its tables in `agent_hub.storage.history`
(02-data-model.md §2.10): `HISTORY` (the trigger `<table>_history` with `hub.keep_row()`; a route overwrites
values), `kept` (only set-once columns are ever set), `cursor`, `projection`, or append-only. **The new columns of
`task` are kept:** each package adds a history trigger of its own on `task` (`task_history_<area>`, `hub.keep_row()`)
that watches its new columns, so every overwrite – by a route, the hub, a rule, a job, a spread of ranks, a work log
– leaves the old value in `row_history`; and each change writes one audit row per changed task (`task.fields` with
its `reason`, `task.rank`, `task.key`, `task.worklog`, `task.worklog_void`; ADR-906, Context, "Who changed what"). `user_settings` and
`notification` are in `HISTORY` already.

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
| `workflow_status` | `category_default` | column | `boolean` (set when the workflow is created, never changed) | NOT NULL | `false` | – | new column |
| `workflow_status` | `archived_at` | column | `timestamptz` | NULL | – | – | new column |
| `workflow_status` | `workflow_status_default` (`workflow_id`, `category`) WHERE `category_default` | unique index | – | – | – | – | new index |
| `workflow_status` | a default status is not archived: NOT (`category_default` AND `archived_at` IS NOT NULL) | check constraint | – | – | – | – | new constraint |
| `workflow_transition` | – | table | – | – | – | – | new table |
| `workflow_transition` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `workflow_transition` | `workflow_id` | column | `uuid` | NOT NULL | – | `workflow(id)` | new column |
| `workflow_transition` | `org_id` | column | `uuid` | NOT NULL | – | – | new column |
| `workflow_transition` | `from_status_id` | column | `uuid` | NULL | – | `workflow_status(id)` | new column |
| `workflow_transition` | `to_status_id` | column | `uuid` | NOT NULL | – | `workflow_status(id)` | new column |
| `workflow_transition` | `conditions` | column | `jsonb` (an array of condition objects, codes and IDs) | NOT NULL | `'[]'` | – | new column |
| `workflow_transition` | `position` | column | `integer` | NOT NULL | – | – | new column |
| `workflow_transition` | `archived_at` | column | `timestamptz` | NULL | – | – | new column |
| `workflow_transition` | `workflow_transition_pair` (`workflow_id`, COALESCE(`from_status_id`, the nil UUID), `to_status_id`) WHERE `archived_at` IS NULL | unique index | – | – | – | – | new index |
| `resolution` | – | table | – | – | – | – | new table |
| `resolution` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `resolution` | `org_id` | column | `uuid` | NOT NULL | – | – | new column |
| `resolution` | `position` | column | `integer` | NOT NULL | – | – | new column |
| `resolution` | `created_by` | column | `uuid` | NOT NULL | – | – | new column |
| `resolution` | `created_at` | column | `timestamptz` | NOT NULL | – | – | new column |
| `resolution` | `archived_at` | column | `timestamptz` | NULL | – | – | new column |
| `resolution` | `resolution_org` (`org_id`, `position`) | index | – | – | – | – | new index |
| `task` | `task_history_workflow` AFTER UPDATE (`hub.keep_row()`, watched `status_id`, `resolution_id`) | trigger | – | – | – | – | new trigger |
| `topic_workflow` | – | table | – | – | – | – | new table |
| `topic_workflow` | `topic_id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `topic_workflow` | `org_id` | column | `uuid` | NOT NULL | – | – | new column |
| `topic_workflow` | `workflow_id` | column | `uuid` | NULL | – | `workflow(id)` | new column |
| `topic_workflow` | `change_pending` | column | `boolean` | NOT NULL | `false` | – | new column |
| `topic_workflow` | `updated_by` | column | `uuid` | NOT NULL | – | – | new column |
| `topic_workflow` | `updated_at` | column | `timestamptz` | NOT NULL | – | – | new column |
| `topic_workflow` | `topic_workflow_use` (`org_id`, `workflow_id`, `topic_id` DESC) – the list of the topics' configuration with `?workflow=` in its order, and its `total` | index | – | – | – | – | new index |
| `event` (existing) | `event_topic` (`scope_id`, `ref` DESC) WHERE `kind` = `'topic.profile'` – the topics of an organization in the order of the list of the topics' configuration (`topic_id` descending; one entry per `ref`, a rename adds an event of the same `ref`), and its `total` | index | – | – | – | – | new index |
| `workflow_change` | – | table | – | – | – | – | new table |
| `workflow_change` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `workflow_change` | `org_id`, `topic_id` | columns | `uuid` | NOT NULL | – | – | new column |
| `workflow_change` | `from_workflow_id`, `to_workflow_id` | columns | `uuid` | NULL | – | `workflow(id)` | new column |
| `workflow_change` | `mapping` | column | `jsonb` (status ID → status ID: every live non-default status of the old workflow, or the archived status and its `move_to`; never a default status, never a resolution) | NOT NULL | – | – | new column |
| `workflow_change` | `workflow_change_open` (`topic_id`) WHERE `done_at` IS NULL | unique index | – | – | – | – | new index |
| `workflow_change` | `requested_by` | column | `uuid` | NOT NULL | – | – | new column |
| `workflow_change` | `requested_at` | column | `timestamptz` | NOT NULL | – | – | new column |
| `workflow_change` | `done_at` | column | `timestamptz` | NULL | – | – | new column |
| `task` | `status_id` | column | `uuid` | NULL | – | `workflow_status(id)` | new column |
| `task` | `resolution_id` | column | `uuid` | NULL | – | `resolution(id)` | new column |
| `task` | `status_at` | column | `timestamptz` | NOT NULL | – (set by the hub and the trigger) | – | new column, backfill: the time of the newest audit row of a status change of the task (`task.fields` with a status, `task.close`) where one exists, else `closed_at` of a closed task, else `created_at` |
| `task` | `task_status_id` (`wg_id`, `status_id`, `last_activity_at` DESC, `id` DESC) WHERE `status_id` IS NOT NULL | index | – | – | – | – | new index |
| `task` | `task_status_sync` BEFORE INSERT OR UPDATE (repairs the row as it would be stored: on insert, and when `status`, `status_id` or `topic_id` differ from the old row, `status_id` becomes NULL unless it names a live (not archived), non-default status of the category `status` in the workflow of the task's topic – during a pending change also of the old workflow –; `resolution_id` becomes NULL when `status` is not `completed`; `status_at` is set on insert and on every change of `status` or `status_id`; for every writer and whatever the feature switch says) | trigger | – | – | – | – | new trigger |
| `workflow`, `workflow_status`, `workflow_transition`, `resolution`, `topic_workflow` | `<table>_history` | trigger (`hub.keep_row()`) | – | – | – | – | new trigger |

Storage: `HISTORY` – `workflow` (`version`, `archived_at`, `archived_by` are overwritten by an edit, an archive and
its taking back), `workflow_status`, `workflow_transition`, `resolution`, `topic_workflow`; `kept` –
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
| `task` | `task_history_types` AFTER UPDATE (`hub.keep_row()`, watched `issue_type`, `type_id`, `parent_id`, `color` and the existing `topic_id`) | trigger | – | – | – | – | new trigger |
| `task` | `task_key_assign` AFTER INSERT OR UPDATE OF `topic_id` (when the topic differs: takes the row lock of the organization's `task_counter` row, ends the open row of `task_key` and, when the new topic has a row of `topic_key_counter`, gives the next number) | trigger | – | – | – | – | new trigger |
| `task` | `task_tree_workgroup` BEFORE INSERT OR UPDATE OF `parent_id`, `wg_id` (the guard of "parent and child share the workgroup": raises when the task's parent or one of its children is in another workgroup; no route changes `wg_id`) | trigger | – | – | – | – | new trigger |
| `task` | `task_subtask_topic` AFTER UPDATE OF `topic_id` (the children of level subtask get the same `topic_id`) | trigger | – | – | – | – | new trigger |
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
| `task` | `rank` | column | `text` COLLATE `"C"`, CHECK `^[0-9a-z]{1,40}$` | NOT NULL (set NOT NULL after the backfill, in the same migration) | – (set by the trigger `task_rank_assign` on insert) | – | new column, backfill per organization by `created_at`, `id` |
| `task` | `task_rank_unique` UNIQUE (`org_id`, `rank`) DEFERRABLE INITIALLY IMMEDIATE | unique constraint | – | – | – | – | new constraint |
| `task` | `task_topic_rank` (`topic_id`, `rank`) WHERE `topic_id` IS NOT NULL | index | – | – | – | – | new index |
| `task` | `task_wg_rank` (`wg_id`, `rank`) | index | – | – | – | – | new index |
| `task` | `task_rank_assign` BEFORE INSERT (a rank after the organization's last when none is given) | trigger | – | – | – | – | new trigger |
| `task` | `task_history_rank` AFTER UPDATE (`hub.keep_row()`, watched `rank`) | trigger | – | – | – | – | new trigger |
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
| `board_column` | `org_id` | column | `uuid` | NOT NULL | – | – | new column |
| `board_column` | `position` | column | `integer` | NOT NULL | – | – | new column |
| `board_column` | `wip_max` | column | `integer`, CHECK > 0 | NULL | – | – | new column |
| `board_column` | `archived_at` | column | `timestamptz` | NULL | – | – | new column |
| `board_column_status` | – | table | – | – | – | – | new table |
| `board_column_status` | `id` | column, PK | `uuid` | NOT NULL | – (a UUIDv7 from the hub's code) | – | new column |
| `board_column_status` | `board_id` | column | `uuid` | NOT NULL | – | `board(id)` | new column |
| `board_column_status` | `org_id` | column | `uuid` | NOT NULL | – | – | new column |
| `board_column_status` | `column_id` | column | `uuid` | NOT NULL | – | `board_column(id)` | new column |
| `board_column_status` | `status_id` | column | `uuid` | NULL | – | `workflow_status(id)` | new column |
| `board_column_status` | `category` | column | `text`, CHECK in (`todo`, `inProgress`, `completed`) | NULL | – | – | new column |
| `board_column_status` | `ended_at` | column | `timestamptz` | NULL | – | – | new column |
| `board_column_status` | exactly one of `status_id`, `category` is set (`category`: the default status of that category in the topic's workflow, whatever the workflow; `status_id`: any other status) | check constraint | – | – | – | – | new constraint |
| `board_column_status` | `board_status_one` (`board_id`, `status_id`) WHERE `status_id` IS NOT NULL AND `ended_at` IS NULL; `board_category_one` (`board_id`, `category`) WHERE `category` IS NOT NULL AND `ended_at` IS NULL | unique indexes | – | – | – | – | new index |
| `board`, `board_column` | `<table>_history` | trigger (`hub.keep_row()`) | – | – | – | – | new trigger |

Storage: `HISTORY` – `board`, `board_column`; `kept` – `board_column_status` (`ended_at` set once; a changed map
ends the row and adds one). `task.rank` is a column of `task` and watched by `task_history_rank`, so the rank a
task had before a move or a spread is kept in `row_history`; a person's move is also the audit row `task.rank` with
the rank before and after, a spread writes no audit row. The unique rule is a **deferrable constraint**, not a plain
unique index: a spread rewrites up to 200 ranks in one transaction and sets the constraint deferred for it (`SET
CONSTRAINTS task_rank_unique DEFERRED`), so no intermediate state fails; the constraint, the trigger and the indexes
have different names (`task_rank_unique`, `task_rank_assign`, `task_wg_rank`, `task_topic_rank`). The list of one
workgroup with `order=rank` reads `task_wg_rank`. The trigger `task_rank_assign` creates the
organization's `task_counter` row when it is missing (`INSERT … ON CONFLICT DO NOTHING`; the first insert of an
organization that names its number finds none) and takes its row lock before it reads the last rank, so two inserts
of one organization never get the same rank. The constraint is checked after every statement (`INITIALLY
IMMEDIATE`) and at the commit only inside a spread.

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
| `sprint` | `sprint_board` (`board_id`, `position`, `id`) – the list of a board's sprints in its order, with `?state=`, and its `total` (closed and archived sprints have no bound) | index | – | – | – | – | new index |
| `sprint` | `start_date` ≤ `end_date`; `state` and the `started_*` / `completed_*` columns agree | check constraints | – | – | – | – | new constraint |
| `sprint` | `sprint_history` | trigger (`hub.keep_row()`) | – | – | – | – | new trigger |
| `task` | `sprint_id` | column | `uuid` | NULL | – | `sprint(id)` | new column |
| `task` | `points` | column | `numeric(5,1)`, CHECK 0 ≤ `points` ≤ 9999.5 and `points` × 2 is whole | NULL | – | – | new column |
| `task` | `task_sprint` (`sprint_id`, `rank`) WHERE `sprint_id` IS NOT NULL | index | – | – | – | – | new index |
| `task` | `task_points` (`wg_id`, `points` DESC, `id` DESC) WHERE `points` IS NOT NULL – the task list's `order=points` | index | – | – | – | – | new index |
| `task` | `task_history_sprint` AFTER UPDATE (`hub.keep_row()`, watched `sprint_id`, `points`) | trigger | – | – | – | – | new trigger |
| `task` | `task_sprint_topic` BEFORE UPDATE OF `topic_id` (sets `sprint_id` to NULL when its sprint's board belongs to another topic than the new one) | trigger | – | – | – | – | new trigger |

Storage: `HISTORY` – `sprint` (dates, position, state and the archive mark are overwritten; `board_id` and `number`
are set on creation and never changed).

### WM-09

| Table | Object | Kind | Type | NULL | Default | Foreign key | Change |
|---|---|---|---|---|---|---|---|
| `task` | `start_date` | column | `date` | NULL | – | – | new column |
| `task` | `due_date` | column | `date` | NULL | – | – | new column |
| `task` | `task_dates`: `start_date` ≤ `due_date` when both are set | check constraint | – | – | – | – | new constraint |
| `task` | `task_due` (`wg_id`, `due_date`, `id`) WHERE `due_date` IS NOT NULL | index | – | – | – | – | new index |
| `task` | `task_start` (`wg_id`, `start_date`, `id`) WHERE `start_date` IS NOT NULL – the task list's `order=start` | index | – | – | – | – | new index |
| `task` | `task_history_dates` AFTER UPDATE (`hub.keep_row()`, watched `start_date`, `due_date`) | trigger | – | – | – | – | new trigger |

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
rebuild-projections`; written with every audit row whatever the feature switch says). `seconds_delta` is the change
of the remaining estimate, read from `task.fields`, `task.worklog` and `task.worklog_void`.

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
| `automation_rule` | `automation_rule_org` (`org_id`, `created_at` DESC, `id` DESC) – the list of the rules, newest first, with `?topic=` and `?archived=true`, and its `total` (archived rules have no bound) | index | – | – | – | – | new index |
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
| `automation_event` | `automation_event_due_once` (`task_id`, ((`created_at` AT TIME ZONE 'UTC')::date)) WHERE `trigger` = `'due.reached'` | unique index | – | – | – | – | new index |
| `automation_run` [AO] | – | table | – | – | – | – | new table, append-only (`hub.refuse_change()`) |
| `automation_run` | `id` | column, PK | `uuid` | NOT NULL | – | – | new column |
| `automation_run` | `rule_id` | column | `uuid` | NOT NULL | – | `automation_rule(id)` | new column |
| `automation_run` | `rule_version` | column | `integer` | NOT NULL | – | – | new column |
| `automation_run` | `org_id` | column | `uuid` | NOT NULL | – | – | new column |
| `automation_run` | `task_id`, `cause_run_id` | columns | `uuid` | NULL | – | – | new column |
| `automation_run` | `topic_id` (the topic of the run's rule, NULL for a rule of the organization; set at the insert – a rule's topic never changes) | column | `uuid` | NULL | – | – | new column |
| `automation_run` | `event_id` | column | `uuid` | NOT NULL | – | `automation_event(id)` | new column |
| `automation_run` | `trigger` | column | `text` | NOT NULL | – | – | new column |
| `automation_run` | `at` | column | `timestamptz` | NOT NULL | – | – | new column |
| `automation_run` | `result` | column | `text`, CHECK in (`done`, `no_match`, `not_permitted`, `failed`, `loop_stopped`, `throttled`) | NOT NULL | – | – | new column |
| `automation_run` | `error_code` | column | `text` | NULL | – | – | new column |
| `automation_run` | `actions` | column | `jsonb` (per action: code, target IDs, outcome code) | NOT NULL | `'[]'` | – | new column |
| `automation_run` | `depth` | column | `smallint` | NOT NULL | – | – | new column |
| `automation_run` | `automation_run_rule` (`rule_id`, `at` DESC, `id` DESC), `automation_run_task` (`task_id`, `at` DESC, `id` DESC) | indexes | – | – | – | – | new index |
| `automation_run` | `automation_run_topic` (`org_id`, `topic_id`, `at` DESC, `id` DESC) – the list of the runs of an organization with `?topic=<id>\|none`, newest first, and its `total`: the page of a project's runs and the page of the runs of the organization's rules (`topic_id` NULL) each read one range of it | index | – | – | – | – | new index |
| `automation_run` | `automation_run_org` (`org_id`, `at` DESC, `id` DESC) – the same list without `?topic=`, and its `total` | index | – | – | – | – | new index |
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
(`answered_at`, `answer`, `answered_by` set once, together); append-only – `automation_run`. The unique index
`automation_event_due_once` is the record that the trigger `due.reached` fired for a task on a UTC day: the job
`work.due` inserts with `ON CONFLICT DO NOTHING`, so a later pass on the same day adds no row.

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
| `task_mention` | `id` | column, PK | `uuid` | NOT NULL | – (a UUIDv7 from the hub's code) | – | new column |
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
| `work_log` | `org_id`, `user_id`, `created_by` | columns | `uuid` | NOT NULL | – | – | new column |
| `work_log` | `task_id` | column | `uuid` | NOT NULL | – | `task(id)` | new column |
| `work_log` | `started_at`, `created_at` | columns | `timestamptz` | NOT NULL | – | – | new column |
| `work_log` | `seconds` | column | `integer`, CHECK 60–604800 | NOT NULL | – | – | new column |
| `work_log` | `voided_at` | column | `timestamptz` | NULL | – | – | new column |
| `work_log` | `voided_by` | column | `uuid` | NULL | – | – | new column |
| `work_log` | `replaces_id` | column | `uuid` | NULL | – | `work_log(id)` | new column |
| `work_log` | `work_log_task` (`task_id`, `created_at` DESC, `id` DESC) – the order of the list of a task's logs, newest first by `created_at` (03-api.md §4.18) | index | – | – | – | – | new index |
| `task` | `estimate_seconds` | column | `integer`, CHECK ≥ 0 | NULL | – | – | new column |
| `task` | `remaining_seconds` | column | `integer`, CHECK ≥ 0 | NULL | – | – | new column |
| `task` | `task_history_time` AFTER UPDATE (`hub.keep_row()`, watched `estimate_seconds`, `remaining_seconds`) | trigger | – | – | – | – | new trigger |

Storage: `kept` – `work_log` (`voided_at`, `voided_by` set once, together; an edit voids the row and adds one).

### WM-23

| Table | Object | Kind | Type | NULL | Default | Foreign key | Change |
|---|---|---|---|---|---|---|---|
| `user_settings` | `shortcuts` | column | `boolean` | NOT NULL | `true` | – | new column |

WM-01, WM-06, WM-08, WM-10, WM-11, WM-13, WM-15, WM-17 … WM-22 and WM-24 … WM-26 change no table.

## 5. Parallel work known when this list was written (2026-12-10)

- Pull request #898 ("Web frontend shows exactly what the database holds") and #896 (the hourly token chart) are
  merged: they are part of the base, and the rule #898 brought (CONTRIBUTING.md, "The frontend shows what the
  database holds") binds every web package of this list (ADR-906, Context; open decision D-906-11).
- The calm-pages package WP-1 converts `/o/:org`, `/o/:org/tasks` and `/o/:org/w/:wg`
  ([calm-pages-work-packages.md](calm-pages-work-packages.md)); WM-11, WM-23 and WM-25 change the same dashboard and
  follow whichever state is on `develop`, never adding an allow-list entry.
- The inventory of client-side calculations ([frontend-logic-inventory.md](frontend-logic-inventory.md), rule E-58)
  moves figures to the hub; no package of this list adds a calculation to a client.
