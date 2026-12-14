# ADR-108: Task dashboard – every task the user reads, across organizations and workgroups, filtered, counted and sorted

Status: Accepted (2026-11-26)
Changed 2026-12-04 (HOME-TOTALS, rule E-58 of the owner: a business figure is computed once, by the hub): the counters over several organizations come from `GET /v1/me/tasks/counts`, which the hub counts over every organization of the user but the ones the client does not list (`exclude_org`, repeated);
the web client and the agent tool no longer add up one answer per organization (sections 3 and 4, the Summary); the rejected alternative of one hub route over all organizations now covers only the task lists.
Changed 2026-12-11 (MY-TASKS, rule E-58 and the owner's order "My tasks"): "only mine" - the owner alone, filtered in the client over the loaded pages and therefore incomplete in a large workgroup - became "My tasks":
the tasks the reader created or is assigned to, filtered and counted by the hub (`mine=1` of the task list and of both counter routes, the reader resolved from the signed request), chosen with one switch "All tasks | My tasks" that puts the counters per status and the order into view and is kept in the address (`?mine=1`);
the agent tool's `--mine` is the same hub filter (sections 1, 3 and 4, the Summary).
Amended by [ADR-796](796-calm-pages.md) (calm pages, rule E-70): section 3 – `/o/:org/tasks` is the landing page of the tasks (the summary and the ten newest tasks), the dashboard of this ADR is its full list `/o/:org/tasks/all`, and its counters and filters stand in the one filter bar of that sub-page, behind "More filters":
"My tasks" is the first filter there (`?mine=1`), and the counters per status that count under it are the ones beside it, never a second row ([06-web.md](../spec/06-web.md) section 5.1a).
Extended by [ADR-906](906-work-management.md) (planned): the board of this ADR stays its own view beside the new status board and its mode of the view switch gets a label of its own, the Home link "Dashboard of all tasks" takes the overview's name, and the overview gains a query beside its filters, saved filters and bulk edit;
the package that changes a statement of this ADR names it in its own pull request.

- [KONZEPT](../KONZEPT.md): [E-41](../KONZEPT.md#e-41) (delivered with it, no rule of its own), [E-04](../KONZEPT.md#e-04), [E-21](../KONZEPT.md#e-21), [E-25](../KONZEPT.md#e-25), [E-26](../KONZEPT.md#e-26)
- Deviates from DESIGN.md: no
- Summary: Task dashboard: the task overview loads every task the user reads in every organization and workgroup and presents captured and agent tasks in the list, table or board mode of one view switch, with counters for the hub's situations, status and urgency from `GET /v1/orgs/{org}/tasks/counts` for one organization and `GET /v1/me/tasks/counts` for several;
  the board's columns are the hub's three `overview` groups plus "closed"; filters cover organization, workgroup, state, situation, status, urgency, person, topic, GitHub organisation, repository, "My tasks" (the tasks the reader created or is assigned to, by the hub) and title, with the order "most urgent first" (`order=urgency`); one click from the menu and Home;
  `agent-platform task overview` and `task list` expose the same task data

A direct order of the client, delivered together with the captured tasks of [E-41](../KONZEPT.md#e-41)
([ADR-107](107-captured-tasks.md)) and without a rule of its own in the concept: "ganz wichtig, wir brauchen ein
dashboard für alle tasks! wo man filtern kann nach Zuständig, prio, status und co".
Under
[E-04](../KONZEPT.md#e-04)/[E-26](../KONZEPT.md#e-26) (the agent tool can do the same) and [E-25](../KONZEPT.md#e-25)
(exactly what was ordered).
Built from the task overview of an organization ([E-21](../KONZEPT.md#e-21), KOR-32), the
agent tool's `task overview` and the situation view per organization (KOR-39), and the ticket fields of
[ADR-107](107-captured-tasks.md) – not beside them.

## Context
- The task overview (`/o/:org/tasks`) lists the tasks of the readable workgroups of **one** organization; the agent
  tool's `task overview` lists working tasks of one organization; the situation view groups one organization's tasks
  by attention.
  A person in several organizations has no single list.
- ADR-107 gave every task status, urgency, person and topic (hub columns, codes and IDs) and the sealed GitHub
  organisation and repository; the lists filter by them.
  "Prio" is that urgency – no second field.
- There are no numbers per status or urgency: the lists are paged (ADR-086), so the client cannot count what it has
  not loaded.
- The hub lists tasks per workgroup only (`GET /v1/workgroups/{wg}/tasks`, right `wg:read`); the readable workgroups
  come from the verified membership log, and a workgroup the user cannot read is never requested.

## Decision

### 1. Counters: `GET /v1/orgs/{org}/tasks/counts`
Right `org:member`, audit read `read.org.tasks.counts`.
The answer is `{by_status: {todo, inProgress, completed},
by_urgency: {low, normal, high, urgent}, total}` over the tasks of the workgroups of the organization the user can
read (the same rule as the situation view, `attention.read.readable_workgroups`; `wg` limits it to one readable
workgroup, an unreadable one is `404`).
The hub filters of the lists apply: `state`, `status`, `urgency`, `assignee`,
`topic` (ADR-107 §5).
**Facets:** the counters per status ignore the `status` filter and the counters per urgency the
`urgency` filter, `total` applies both – so every counter says how many rows a click on it gives, also while another
status or urgency is chosen.
The sealed filters (title search, GitHub organisation and repository) never
reach the hub and narrow only the list.
"My tasks" (`mine=1`: the caller created the task or is assigned to it, also
through an agent account of the caller; contracts/changes/MY-TASKS.md) is a hub filter like the others: the counters
count exactly the listed set, and their facets hold under it.
One `GROUP BY status, urgency` over the indexed columns of ADR-107; the
answer carries codes and numbers only.

### 1a. The start page's situations as a filter
The first design used the three coarse groups **In progress**, **Waiting for a question** and **No agent**.
HOT-53
replaced them with the hub's situations (`answer`, `person`, `merge`, `decision`, `stuck`, `paused`, `result`, `todo`,
`working`), which are now the dashboard filter and its first counter group.
The client shares that closed list as
`OVERVIEWS`; it does not derive a second state model.

- The task-list and count routes take both `overview` (the three coarse groups `working`, `waiting`, `no_agent`) and
  `situation` (the nine situations of HOT-53).
  The counts answer both `by_overview` and `by_situation`; each facet
  ignores its own selected value while calculating that facet.
- The dashboard filters by `situation` and shows its first counter group from `by_situation`.
  The board instead places
  each loaded row by its attention `overview`.
- A captured task that was never started is represented by the hub's situation and counts there; the client does not
  infer a counter group from task or session state.
- A row frame does not carry the attention record: a list filtered by situation keeps the rows it holds and takes no new
  one from a frame, and loads again when a row of its workgroups appears or changes its state; the counters do the
  same.
- The agent tool also exposes the coarse facet: `--overview working|waiting|no-agent` on `task overview` and `task
  list`; `counts.by_overview`.

### 2. Order "most urgent first"
`GET /v1/workgroups/{wg}/tasks` takes `order=urgency` beside `activity` and `created`: urgency rank descending
(`urgent`, `high`, `normal`, `low`), then latest activity, then task ID, with a cursor of its own
(`{at, id, rank}`, opaque to the client).
Clients merge several workgroups' lists in the same order (the cut-off of
KOR-32 applies to every order).

### 3. Web: the task overview becomes the dashboard
The route stays `/o/:org/tasks` ("Tasks" in the menu, the bottom bar on a phone) and gains a link on Home ("Dashboard of
all tasks"), one click each.
(Amended by [ADR-796](796-calm-pages.md): `/o/:org/tasks` is the landing page of the
tasks, and what this section describes is its full list `/o/:org/tasks/all`,
[06-web.md](../spec/06-web.md) section 5.1a.)
It lists every task of every organization of `GET /v1/me` whose log is verified and every
workgroup there the user can read – captured tasks and agent tasks in one loaded set – with "organization · workgroup" per
row when there are several organizations.
"More filters" of the sub-page's filter bar (amended by
[ADR-796](796-calm-pages.md): the one filter bar of the full list, no card of the page's own) contains the counters of the
hub's situations (§1a), per status and per urgency over exactly the organizations listed (of one its
`…/tasks/counts`, of several
`GET /v1/me/tasks/counts`, counted by the hub over every organization of the user but the ones named in
`exclude_org`: an organization whose log is not verified, or that a saved view did not choose, is neither listed nor
counted; one request names at most 100, so while more are not listed the hub counts the listed workgroups (`wg`, at
most 100), else the counters stay pending without a request; the workgroups a saved view chose
(ADR-455 section 6) are counted by the hub alike: one by its organization's route, several by
`GET /v1/me/tasks/counts?wg=…`, at most 100); a click on one sets that
filter, a second click clears
it.
The same view switch of ADR-455 presents the rows as list, table or board.
"More filters" of the filter bar
contains the counters and the remaining filters; every active filter is a chip of the bar, and its one "Reset" clears
them all.
The board has the four columns waiting, working, no agent and
closed, taken directly from each loaded row's hub attention `overview` (null is closed; a missing record is not
placed), without another request or a client-side state derivation.
In board mode the chosen situation is kept but
not applied: the columns are the four overview groups, and suspending the situation filter lets every column show all
its tasks.
Returning to list or table applies the situation filter again.
Filters:
organization, workgroup, state, situation, status, urgency (Prio), person (Zuständig), topic,
GitHub organisation and repository, "My tasks", title search; they combine.
"My tasks" is the switch "All tasks |
My tasks" beside the workgroup filter: one click asks the hub for the tasks the reader created or is assigned to
(`mine=1`), in every mode; while it is on, the counters per status and the order stand right below it instead of in
the closed card, and the address keeps it (`?mine=1`).
(Amended by [ADR-796](796-calm-pages.md): "My tasks" is the
filter "Whose tasks: My tasks" of the filter bar of the full list, the first one behind "More filters"; the counters
per status that count under it are the status counters there, and the order is the shell's "Sort by".)
Sort: latest activity (default), newest,
most urgent.
The counters load again when a filter changes, when a row of the shown workgroups appears or changes its
state, status, urgency or person (a live row frame), and after a reconnect.
"Capture task" stays (in the route's organization).
Filters stay in the screen's state, not in the URL (a
search text in the address would reach the hub) - but for "My tasks" and the situation, which name no content.
(Amended by [ADR-796](796-calm-pages.md), C4: the filters with closed values or IDs and the order stand in the query
of the address, the search text in its fragment, which a browser never sends.)

### 4. Agent tool: `task overview` and `task list`
`agent-platform task overview` is the same dashboard: every readable workgroup of every organization of the user
(`--org` one organization, `--wg` one workgroup), the filters `--state` (a task state or `open`), `--mine`,
`--search`, `--overview`, `--status`, `--urgency`, `--assignee`, `--topic`, `--github-org`, `--repo`, the order `--order
activity|created|urgency`; the answer has the rows with organization and workgroup, the organizations and workgroups
read, and the `counts` of exactly the organizations read (without `--org` and `--wg` every organization of the user,
the hub's count `GET /v1/me/tasks/counts` without a filter; none counts none).
`task list --org`
without an attention category is the dashboard of that organization;
`task list --wg` takes the same filters, `--order` and `--search`.
`--mine` is "My tasks" of the web: the tasks the user created or is
assigned to, also through an agent account of the user - the hub's filter `mine=1` on every list and on the counters,
never a filter of the tool's own.
The MCP server reaches both through `run`/`search`.

## Consequences
- One loaded task set for every task a person may read, presented as list, table or board; the numbers come from the hub and are right without loading
  every page.
- The hub answers counts per readable workgroup set – codes and numbers it already holds; it learns nothing new.
- A dashboard over many organizations requests one list per readable workgroup and one counter request
  (`GET /v1/me/tasks/counts`; it names the organizations it does not list – not verified, or not chosen by a saved
  view –, at most 100; while more are not listed it names the listed workgroups with `wg` instead, at most 100; only
  when neither fits do the counters stay pending - dashes, no request, no error); the lists stay paged and bounded as
  before (ADR-086).
- Rollout: the hub first (route, order), then web and agent tool; an older hub answers the counter request with `404`
  and the dashboard says that the counts could not be loaded, the list works.

## Specification and evidence
- 03-api.md §4.6 (counts route, order `urgency`, `overview`), 06-web.md §5.1a (dashboard); contracts:
  `api/orgs-tasks-counts.request.json`, `api/orgs-tasks-counts.response.json`, `api/workgroup-tasks.request.json`
  (`order`, `overview`), `audit/read.org.tasks.counts.json`; `agent-parity.md` (`tasks-dashboard`).
- Evidence: hub tests (facets, readable workgroups only, one workgroup, `order=urgency` with paging, the overview
  filter and counters, a captured task's record `done/idle`, every record in exactly one overview); contract tests;
  web unit tests (counters, order, merge, two organizations, click on a counter) and end-to-end tests on desktop and
  phones (two organizations, counters, click to filter, person, organization, order, search); agent tool tests against
  the hub double and the real hub.

## Alternatives considered
- A new screen beside the overview: two lists of the same tasks (the order asks to build it from the existing overview).
- Counting in the client: wrong as soon as a list has a further page.
- One hub route for the task lists over all organizations: the rights, keys and logs are per organization; the client
  already verifies each organization's log and merges the lists.
  This rejection covers only the task lists: since
  HOME-TOTALS the counters over several organizations are one hub route, `GET /v1/me/tasks/counts` (codes and numbers
  only, no sealed content; the organizations the client does not list are left out with `exclude_org`).

## Deviation from DESIGN.md
None beyond ADR-001.
