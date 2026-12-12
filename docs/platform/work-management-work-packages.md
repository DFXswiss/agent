# Work management: the work packages WM-01 … WM-26

The packages that build [ADR-906](adr/906-work-management.md) (rule [E-77](KONZEPT.md#e-77)). This list fixes what
each package is, what it depends on and who owns a function two packages could both claim. It fixes nothing a
package settles itself: its routes, contracts, database changes, pages, commands and tests are written by the
package, in its own pull request.

## 1. Rules for every package

The rules are those of the repository; this list points to them and adds only what is particular to this work.

1. **Draft pull request first, one topic per pull request, two reviews** – `CONTRIBUTING.md` ("Ready for review",
   "Pull request text") and `docs/pull-request-lifecycle.md` of the repository; the CI start rule is
   [ADR-902](adr/902-no-ci-before-review-1.md) with [ADR-889](adr/889-one-ci-start-rule.md). After opening its
   draft pull request and before the first code, a package checks for parallel work – open pull requests, branches
   and tasks that touch the same files – and coordinates instead of colliding.
2. **Behind the feature switch** – ADR-906 §11 and the invariants 10 and 11 of its §12: everything a package adds is
   reachable only while `work_management` is on, the integrity of stored data stays on, and an existing page, route
   or command behaves as before while the switch is off. Every package tests both states.
3. **The invariants of ADR-906 §12** hold for every package; an exception is recorded in the package's amendment of
   the ADR, with its reason.
4. **Complete coverage with a real PostgreSQL** – `CONTRIBUTING.md`, "Complete test coverage is mandatory".
5. **Migrations** – `CONTRIBUTING.md`, "Migrations", and [ADR-504](adr/504-migration-ids-instead-of-numbers.md).
   **A package names its database changes in the thread of its pull request,** one row per change: table, column,
   kind of object (column, index, constraint, trigger), exact type, NULL or NOT NULL, default, the target of a
   foreign key, and the kind of change (added, changed, backfilled).
6. **Each package writes its own specification** (invariant 14): its sections of the specification documents, its
   contracts with their fixtures, its rows of [agent-parity.md](agent-parity.md) for every route a browser calls,
   and the amendment of its section of ADR-906 – the routes, rights, bounds, pages and commands it built and every
   statement of an existing ADR or specification it changed.
7. **Calm pages and one place** – `CONTRIBUTING.md` ("Calm pages"), `REVIEW.md` ("Calm pages (E-70)", "Every view in
   one place") and [ADR-796](adr/796-calm-pages.md): a web package builds its pages from the building blocks, adds
   no entry to the allow-list of the calm guard and enters each page into the one-place check.
8. **Design acceptance of every web package.** Before it asks for its reviews, the package takes screenshots of
   every new screen and dialog – light and dark, desktop and phone – in its work VM, against the real hub with the
   data of its end-to-end tests, and attaches them to its pull request. The pull request says for each screen which
   decision of ADR-906 §10 it shows.
9. **Use what already exists** – `REVIEW.md`: the pull request lists what it reused and what it added, each with
   file and line, starting from ADR-906 §13.
10. **The working draft.** The branch `docs/work-management-design-detail` holds an earlier, detailed draft of this
    design: tables, routes, fields, bounds, pages, commands and test lists for every package. A package starts from
    it and checks every statement of it against the base and against ADR-906 before it takes it over; where the
    draft and ADR-906 differ, ADR-906 holds. The draft is not part of the repository's documents.

## 2. The packages

Kind: **hub** – the hub with its contracts and migrations and the agent tool's side of everything it adds; **web** –
the web client; **acceptance** – end-to-end tests and documents. A package that carries more than its kind says so in
brackets, and no package carries anything its kind does not name, with one exception that holds for every kind: a
package whose scope names a sealed event kind enters that kind, in its own pull request, at every place the base
keeps the list of event kinds or a kind's body, and at the hub's switch gate for the kind (ADR-906 §12, invariant
10). It finds those places by following an existing kind such as `view.profile` through `contracts/`, `src/`,
`web/src/` and the tests that keep them equal; among them are the enum `contracts/enums/event-kinds.json`, the kind's
file, which is a reference to its body in `contracts/events/objects.json`, the copies of the kind table `KIND_RULES`
in the hub, the runner and the web client, and `OTHER_KINDS` of `web/src/core/store/focus.ts`. Those places lie in
the contracts, the hub, the runner and the web client, so this is the one thing a package changes outside its kind;
the runner's copy is a check of the sealed log and decides nothing (E-62, E-76).

| Package | Kind | Scope | ADR-906 |
|---|---|---|---|
| WM-01 | hub, web | The feature switch per environment and the extension points every later package declares through: the feature of a route, the registry of task fields, the per-reader object, the web client's and the agent tool's read of the switch. | §11 |
| WM-02 | hub | Workflows with statuses in three categories, transitions and conditions; the built-in default workflow; the resolutions of the organization; the hub's enforcement and its answer of the moves a task may take; the status of a task moved to another topic; what the hub holds about a topic; the sealed event kinds for the names of workflows, statuses, transitions and resolutions. | §1 |
| WM-03 | hub | Issue types, built-in and own, with the closed list of icon codes a type takes, and the types a topic offers; the hierarchy in three levels within one workgroup; children and their progress; keys per topic with their start and the adoption of an existing number list; the sealed event kinds for the name of an own type and for the key prefix of a topic, whose form the sealing client checks; the hub's resolution of a key to its task, the agent tool's acceptance of a key wherever a command names a task, and the key beside the handle in every object the tool answers for a task (on the base those objects are built in several modules, which all form the handle with `handle` of `src/agent_platform/agentnames.py`). | §2 |
| WM-04 | web, hub (one setting of the person, with its command) | The theme: semantic colour tokens with a light and a dark set for every page of the app, and the person's choice as a central setting; what has a look of its own on the base – among it the public landing page – keeps it (ADR-906 §10). | §10 |
| WM-05 | hub | The rank and its moves; boards with their configuration, the computed default board, the board the hub computes with columns, swimlanes and WIP marks; the sealed event kind for the names of a board and its columns and for its quick filters. | §3 |
| WM-06 | web | The shared parts of the work pages: lozenge, type and priority icons (one drawing per code of WM-03's list of type icons, checked by a test, and one per urgency), avatar, key link, progress, drag and drop with its keyboard equivalent and its pending state until the hub answers; the ticket parts of the existing row and card; the one shared part that names a task – its key before its title, as a link, `#<number>` where a topic has no keys –, applied at every kind of place of the web client that names a task: lists and cards, the task page with its links and history, pull-request rows, notifications, the start tree, operation cards (only the task a card names; the `#<number>` of an issue or a pull request is left alone, and a task the reader cannot read stays as invariant 2 says), and the support, monitoring, audit and usage pages; what a reader who cannot open the organization's sealed events sees instead – of a key, of a status name and of a type name – is ADR-906 §12, invariant 16, which these shared parts implement in one place; the key link, applied where the web client renders sealed text – prompts (`LinkedText`), an agent's output and whiteboard entries (`Markdown`), a task's description; the shared read of the per-reader object. | §10, §2, §3 |
| WM-07 | hub | Sprints with their states, start and completion; a task's sprint with the unit of a parent and its sub-tasks; story points; the backlog the hub computes; the board's estimate unit and sprint health; the notification kind of a sprint's start and end; the sealed event kind for a sprint's name and goal. | §4, §9 |
| WM-08 | web | The task page in two columns: status button with the hub's transitions, type, parent picker, children with progress, key, epic colour; the link form of the task page accepts a key. | §10, §1, §2 |
| WM-09 | hub, web (the time zone in the shared read of the per-reader object) | Start and due date; the overdue state for the reader's day, for which it extends the time zone of a request to the per-reader object and puts it into the web's shared read; the timeline the hub computes with spans and dependencies; the one job that finds the tasks whose due day is reached, sends the notification kind of a due day and records the event for the rules. | §5, §9, §12 |
| WM-10 | hub | The query core: the grammar, the field lists and the shared vectors; the parser, resolver and splitter of the agent tool, with the rule which predicates a client can evaluate; the hub part of a query as a filter of the task list and the counters, the count of a query's result per value of a hub field and the order of the task list by a hub field, with the time zone of a request on those routes and the functions of the reader's day resolved by it; the agent tool's search, which names the zone of its machine; saved filters, with their sealed event kind. | §6, §12 |
| WM-11 | web | The query language in the web client: its parser against the shared vectors, the query field with completion beside the simple filters, which sends the reader's time zone with a query, saved filters, the query in the header search. | §6, §10 |
| WM-12 | hub | The projections of the audit rows and the five reports computed from them; it names its projection tables in the row of rule E-66 in part D of the concept when it builds them. | §7 |
| WM-13 | web | The report pages of a topic. | §7, §10 |
| WM-14 | hub | Automation rules: the catalogs of triggers, conditions and actions; running rules with the rights of the person who last saved them; the job that runs rules; the record of every run; loop protection; the offer to start an agent; the notification kinds of an offer and of a rule's notice; the sealed event kind for a rule's name and description. | §8, §9 |
| WM-15 | web | Automation in the web client: the rules of a topic and of the organization with their templates, the runs, the offer on the task page. | §8, §10 |
| WM-16a | hub | Watchers; the notification mechanism – the notification of a change to the watchers, a person's preferences per kind, the extension point through which a package adds a kind – with the kinds of its own data (assignment, status and other changes, mention); mentions named to the hub. | §9 |
| WM-16b | hub | Time logging with voided and replaced logs and the sealed event kind for a log's note; the original and remaining estimate; the sums of a task and its children. | §9 |
| WM-17 | web | Watchers, the sentences and preferences of the notifications of WM-16a, the mention picker, time tracking and estimates on the task page. | §9, §10 |
| WM-18 | web | Navigation: the list of topics, the shell of an open topic's views in the sidebar, the header search and "Create" with the capture form's type and parent. | §10, §2 |
| WM-19 | web | Configuration pages: a topic's settings (workflow, types, key, boards with their quick filters and the unit they count in), the workflow editor, the resolutions and the issue types of the organization. | §1, §2, §3, §4, §10 |
| WM-20 | web | The status board with drag and drop, swimlanes, WIP marks, quick filters and its sub-pages. | §3, §10 |
| WM-21 | web | Backlog and sprints: planning by drag and drop, creating, starting and completing a sprint, the sprint choice and sprint health of the board, sprint and points on the task page and in "Create". | §4, §10 |
| WM-22 | web | The timeline with bars, arrows, zoom and editing; start and due date on the task page and in "Create". | §5, §10 |
| WM-23 | web, hub (one setting of the person, with its command), agent tool (bulk edit) | Keyboard shortcuts with their central switch, the command palette, bulk edit in the web client and in the agent tool: the existing write of one task sent once per chosen task, the hub's result shown per task, no bulk route and no count of the client. | §10 |
| WM-24 | web, agent tool (dashboards) | Dashboards and gadgets in the web client and the agent tool, with the sealed event kind that holds a dashboard; the label of the Home link to the task overview. | §7, §10 |
| WM-25 | web, agent tool (list, history, import) | Tickets keep working: the existing table, its groups and filters, the history and the import know the new fields, in the web client and the agent tool; both clients' sorts, group counts and range filters over values the hub holds – the table's and those of the agent tool's list – (the number, creation and last activity with their day ranges among them) are sent to the hub as a query, and stay as today while the switch is off. | Context (the statements it changes), §12 (invariant 7) |
| WM-26 | acceptance | The end-to-end flows of section 6, the check that every place of the web client that names a task shows its key, and to a reader who cannot open the organization's sealed events what invariant 16 of ADR-906 says, the final screenshots, rule E-77 and its documents marked built. | all |

## 3. Dependencies

A package depends on another when it cannot be built or tested without what the other merges.

| Package | Depends on | Why |
|---|---|---|
| WM-01 | – | |
| WM-02 | WM-01 | the switch and the registry of task fields |
| | WM-10 | it registers the query fields of its columns |
| WM-03 | WM-02 | a condition over the children joins the condition catalog; a topic move follows the status rule |
| | WM-10 | the query fields of type, parent, epic and key |
| | WM-01 | the per-reader object, to which it adds the progress of the children |
| WM-04 | WM-01 | the theme choice is a new setting and control, gated by the switch |
| WM-05 | WM-02 | a column is a set of statuses of a workflow |
| | WM-03 | the swimlane by epic; a card carries type and key |
| | WM-10 | the board is filtered by the hub part of a query |
| WM-06 | WM-01 | the per-reader object, whose shared read in the web client it builds |
| | WM-04 | the parts are drawn with the theme's tokens |
| | WM-02 | the lozenge shows a status and its category |
| | WM-03 | type icon, key link, epic badge and progress show what WM-03 answers; the key link resolves a key through WM-03 |
| WM-07 | WM-01 | the per-reader object, to which it adds the point sums of the children |
| | WM-02 | a condition on the points joins the condition catalog |
| | WM-03 | sub-tasks follow their parent; an epic is in no sprint |
| | WM-05 | a sprint belongs to a board and extends the computed board |
| | WM-10 | the query fields and functions of sprints and points |
| | WM-16a | the notification mechanism, through which it adds the kind of a sprint's start and end |
| | WM-16b | a board that counts in time reads the remaining estimate |
| WM-08 | WM-02, WM-03 | the status button; type, parent, children, key |
| | WM-05 | the children are listed by rank |
| | WM-06 | the shared parts |
| WM-09 | WM-01 | the per-reader object, to which it adds the overdue state |
| | WM-02 | a condition on the due date joins the condition catalog |
| | WM-03, WM-05 | the timeline lists epics and their children by rank |
| | WM-06 | the web's shared read of the per-reader object, into which it puts the time zone in the same change in which the hub takes it there |
| | WM-10 | the query fields of the dates; the time zone of a request, which it extends to the per-reader object |
| | WM-16a | the notification mechanism, through which it adds the kind of a due day |
| WM-10 | WM-01 | the switch; it needs only the columns a task has today |
| WM-11 | WM-10 | the grammar, the vectors, the hub part of a query and the time zone its routes take |
| | WM-18 | the header search it extends |
| WM-12 | WM-02, WM-07 | the projections read status and sprint changes |
| | WM-16b | the reports in time read the estimates and the logged work |
| | WM-10 | the day buckets of a report take the time zone of a request |
| WM-13 | WM-12 | the report data |
| | WM-18 | the navigation |
| WM-14 | WM-10 | a condition is the hub part of a query |
| | WM-02, WM-03, WM-05, WM-07 | triggers and actions read statuses, children and the sprints of a board |
| | WM-09 | the due dates, and the event of WM-09's due-day job, which its trigger "a due day reached" consumes |
| | WM-16a | the action that adds a watcher; the notification mechanism, through which it adds the kinds of an offer and of a rule's notice |
| WM-15 | WM-14 | rules, runs, offers |
| | WM-08 | the offer stands on the task page |
| | WM-11 | a rule's condition is edited as a query |
| | WM-19 | the organization's configuration pages |
| | WM-17 | it adds the sentences of its kinds and their entries to the preferences page WM-17 builds |
| | WM-18 | the navigation |
| WM-16a | WM-01 | which field changes notify is part of the field registry; "watching" is a per-reader part |
| | WM-10 | the list function of the watchers of a task (a relation with many values per task is a list function, not a field: ADR-906 §6); a predicate on the reader's own watching may still be a field, whose value the per-reader part of the row carries |
| WM-16b | WM-01 | the per-reader object, to which it adds the time sums of the children |
| | WM-03 | the sums over the children of a task |
| | WM-10 | the query fields of time |
| WM-17 | WM-16a, WM-16b | their data |
| | WM-08 | the detail column it adds to |
| WM-18 | WM-03 | topics with keys; "Create" takes type and parent |
| | WM-06 | the shared parts |
| WM-19 | WM-02, WM-03, WM-05 | what it configures |
| | WM-07 | archiving a board settles its sprints; the unit a board counts in |
| | WM-11 | a quick filter is edited as a query |
| | WM-18 | the navigation |
| WM-20 | WM-05 | the computed board |
| | WM-06 | the card and drag and drop with its pending state |
| | WM-08 | a card opens the task page and uses its status menu |
| | WM-11 | quick filters are resolved and split by the web's query module |
| | WM-18, WM-19 | the navigation; the board links to its configuration |
| WM-21 | WM-07 | sprints and backlog |
| | WM-20 | the board it adds the sprint choice to; shared rows |
| | WM-06 | drag and drop with its pending state, for ranking and planning |
| | WM-08 | the detail column it adds sprint and points to |
| | WM-17 | it adds its kind's sentence and its entry to the preferences page WM-17 builds |
| | WM-18 | the navigation; the capture form it adds sprint and points to |
| WM-22 | WM-09 | the timeline data |
| | WM-06 | drag and drop with its pending state, for the bars |
| | WM-08, WM-18 | the detail column; the navigation and the capture form it adds the dates to |
| | WM-17 | it adds its kind's sentence and its entry to the preferences page WM-17 builds |
| WM-23 | WM-08, WM-18 | shortcuts act on the task page and the lists |
| | WM-17, WM-21, WM-22 | the palette and bulk edit offer watch, log work, sprint, points and dates |
| | WM-13, WM-20 | the shortcuts that lead to the reports and the board |
| WM-24 | WM-10 | a gadget's figure is the hub's count of a query, also per value of a hub field |
| | WM-11 | a gadget is a saved filter or a query |
| | WM-12 | a report gadget reads a report of WM-12 and sends its time zone to it |
| | WM-13, WM-20 | a gadget links to a report or a board, its one place |
| | WM-21 | the gadget of sprint health links to its one place on the board |
| | WM-18 | the navigation |
| WM-25 | WM-02, WM-03, WM-07, WM-09, WM-16a, WM-16b | the fields whose columns, groups, history entries and import columns it adds |
| | WM-06 | icon, key link and lozenge of the new columns |
| | WM-10 | the table's sorts and group counts over a hub value are the hub's orders and grouped counts; its ranges are a query, with the time zone of the request for a day range |
| | WM-11 | a table filter over a hub value without a simple filter is sent as a query |
| WM-26 | all | |

### Waves

A wave is the set of packages all of whose dependencies are in earlier waves; the packages of a wave can be built in
parallel.

| Wave | Packages |
|---|---|
| 1 | WM-01 |
| 2 | WM-04, WM-10 |
| 3 | WM-02, WM-16a |
| 4 | WM-03 |
| 5 | WM-05, WM-06, WM-16b |
| 6 | WM-07, WM-08, WM-09, WM-18 |
| 7 | WM-11, WM-12, WM-14, WM-17 |
| 8 | WM-13, WM-19, WM-22, WM-25 |
| 9 | WM-15, WM-20 |
| 10 | WM-21 |
| 11 | WM-23, WM-24 |
| 12 | WM-26 |

## 4. Cross-package functions

Only functions that two packages could both claim; everything else belongs to the package whose scope names it.

| Function | Owner |
|---|---|
| The per-reader object | WM-01 owns the mechanism; each part is added by the hub package of its data |
| A transition condition that needs another package's data (children done, points given, due date given) | the package of the data adds it to WM-02's catalog |
| The query field of a task column | the hub package that adds the column, for the hub and the agent tool; the web parser reads the same field lists (WM-11). It enters the field at three places (ADR-906 §6): the hub's registry (`agent_hub/<area>/query_fields.py`, discovered), `contracts/query/fields.json`, and the agent tool's tables `HUB_FIELDS` and `FUNCTIONS` of `agent_platform.queryplan`, which have no discovery and are edited by hand (a function that answers a time also in `MOMENTS`); a relation with many values per task is a list function, not a field |
| The hub's count per value of a hub field and its order of the task list by a hub field | WM-10 owns the mechanism; the package that adds a hub field registers it for grouping and ordering with the field's description; WM-24 (gadgets) and WM-25 (the table) use it |
| Drag and drop with its pending state (ADR-906 §10) | WM-06 owns it; WM-20 (columns and rank), WM-21 (backlog ranking, sprint planning) and WM-22 (timeline bars) use it and build no second behaviour |
| What names a status when that status goes (ADR-906 §1) | WM-02 owns the path of a status that goes; WM-05 extends it for boards and WM-14 for rules, each for its own object |
| The icon of an issue type (ADR-906 §2, §10) | WM-03 owns the closed list of icon codes at the hub, which refuses any other code; WM-06 draws one icon per code, and its test fails for a code without a drawing; a new code is added in both places in one pull request, by the package that needs it |
| A new sealed event kind | the package whose scope names it, whatever its kind, enters it at every place the base keeps the list of event kinds or a kind's body, by the rule of section 2 |
| A board's quick filters | stored with the board by WM-05, edited by WM-19, applied by WM-20 |
| The label of the existing situation board, so that "Board" names one thing | WM-20, when the status board exists |
| Sprint health | computed by WM-07; shown on the board by WM-21, its one place; a gadget of WM-24 links there |
| The unit a board counts in (points, time, tasks) | WM-07, with the points, as part of the board's configuration that WM-05 built; edited on the configuration pages of WM-19 |
| The time zone of a request (ADR-906 §12, invariant 15) | WM-10 builds it at the hub for the routes that take a query, resolves the functions of the reader's day with it and sends the machine's zone from the agent tool's search; WM-11 sends it from the web's query field; WM-09 extends the same parameter to the per-reader object and puts it into the web's shared read (WM-06's) in the same change – not earlier, because the hub refuses a query parameter a route does not declare (`check_query` of `src/agent_hub/http/pipeline.py`); a later hub package that answers a day-dependent figure declares the same parameter on its routes, and every reader of such a figure sends its zone – a page or a gadget of the web client the reader's, a command of the agent tool the machine's –, each built by the package of that page, gadget or command |
| Whether the client can evaluate a predicate over a field (ADR-906 §6) | the package that adds the field declares in the field's description whether the rows carry its value; WM-10 owns the rule, the refusal and the shared vectors, and both parsers enforce it |
| The label of the Home link to the task overview, once "Dashboards" names the pages of gadgets | WM-24 |
| A notification kind at the hub | WM-16a builds the mechanism and the kinds of its own data; the package of the data adds its kind through the mechanism: WM-07 a sprint's start and end, WM-09 a due day, WM-14 an offer and a rule's notice |
| The due-day job | WM-09 builds the one job: it finds the tasks whose due day is reached (the UTC day, invariant 15), sends the notification and records the event; WM-14's trigger consumes that event and builds no second job, and WM-14 builds the job that runs rules |
| The sentence of a notification kind in the web client, with its entry among the preferences | WM-17 for the kinds of WM-16a and the preferences page; WM-21 for a sprint's start and end; WM-22 for a due day; WM-15 for an offer and a rule's notice |
| The detail column of the task page | WM-08 builds it; WM-17 adds watchers and time, WM-21 sprint and points, WM-22 the dates, WM-15 the offer |
| The fields of the capture form ("Create") | WM-18 type and parent; WM-21 sprint and points; WM-22 the dates |
| The navigation entry of a view of a topic | the package that builds the view's page; WM-18 owns the shell and its list of views |
| Table columns, groups, filters, history entries and import columns of a new field | WM-25, not the hub package of the field |
| The history entry of a change made by a rule | WM-14 in the agent tool, WM-15 in the web client |
| Bulk edit in the agent tool | WM-23, with the web's bulk edit; both send the existing write of one task and build no route |
| A key where a task is named | WM-03 builds the hub's resolution of a key, the agent tool's acceptance of a key in every command that names a task and the key in every object the tool answers for a task; WM-06 builds the shared part that names a task and applies it at every place of the web client that names one, and builds the key link and applies it in the renderers of sealed text; WM-08 makes the link form of the task page accept a key; what a reader who cannot open the organization's sealed events sees instead of a key, in a name and in a text, is invariant 16 of ADR-906, implemented in WM-06's shared parts alone; WM-26 checks that no place was left out, for both kinds of reader |
| The setting of a person at the hub with its command (theme, shortcut switch) | the web package that needs it: WM-04, WM-23 |
| The statements about a project level (ADR-906, D-906-1), if the owner decides for a project | WM-18 amends the requirements R-2.10 and R-12.2, the glossary entry "Task" of `00-overview.md`, the end-to-end case E2E-08 and the title of the test in `web/e2e/whiteboard.spec.ts`; the concept's part A keeps its wording, and the owner's decision is a rule of its part B |
| Marking rule E-77 built: the KONZEPT entry, its row of open deviations, the requirement row | WM-26 |

## 5. Tests

Every package brings, as far as its kind has them: hub tests against a real PostgreSQL, contract tests with valid
and invalid fixtures, tests of the agent tool against the real hub, unit tests of the web client, and end-to-end
tests on desktop and phone for each page it builds – each with the switch on and off. Which tests those are is the
package's to settle and to list in its pull request.

## 6. The acceptance package WM-26

WM-26 changes no function. It proves the whole with one Playwright end-to-end test per flow, against the real hub
with a real PostgreSQL, on desktop and phone, in an environment with the switch on:

1. create an epic with stories and sub-tasks;
2. plan a sprint from the backlog;
3. start the sprint;
4. move cards on the board through a custom workflow;
5. see the burndown;
6. find tasks with a query;
7. see the epics on the timeline;
8. set up one automation rule and see it run;
9. existing tasks, saved views and imports keep working – with the switch on and with it off – and no data is
   deleted.

It also runs every flow that has a command with the agent tool, attaches the final screenshots of every screen in
light and dark, desktop and phone, and turns rule E-77 and its documents into the built state.
