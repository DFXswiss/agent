# ADR-906: Work management – workflows, issue types, keys, rank and boards, sprints, timeline, a query language, reports, automation, watchers and time logging on top of the captured tasks

Status: Accepted (2026-12-10) as the design of rule E-76. Specified, not built: the work packages WM-01 … WM-26
([work-management-work-packages.md](../work-management-work-packages.md)) build it behind the feature switch of
section 11; until a package is merged the built state of the documents it names holds. Extends
[ADR-107](107-captured-tasks.md), [ADR-108](108-task-dashboard.md) and [ADR-455](455-jira-like-tickets.md); nothing of
them is superseded. The open decisions of the owner are listed in section 13.

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76), [E-41](../KONZEPT.md#e-41), [A22](../KONZEPT.md#a-22), [E-04](../KONZEPT.md#e-04), [E-26](../KONZEPT.md#e-26), [E-50](../KONZEPT.md#e-50), [E-58](../KONZEPT.md#e-58), [E-61](../KONZEPT.md#e-61), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67), [E-70](../KONZEPT.md#e-70)
- Deviates from DESIGN.md: no
- Summary: The captured tasks become a complete work management that a person who knows Jira finds their way around at once: workflows with statuses in three categories and transitions, issue types with a hierarchy and keys per topic, a rank, status boards with drag and drop, sprints and a backlog, start and due dates with a timeline, a query language, reports and dashboards, automation rules, watchers, notifications and time logging. The hub holds IDs, codes, numbers and times and computes every figure; every name and text stays sealed; nothing is deleted; old clients keep working; everything ships behind one feature switch per environment

One pull request adds one ADR number ([README.md](README.md)), so the eleven decisions of this design are the sections
1 to 11 of this one ADR, each with its own context, decision, zero-knowledge table, contracts, rights, bounds, routes,
commands and alternatives. Other documents cite them as "ADR-906 §n".

## Context

The owner ordered ([E-76](../KONZEPT.md#e-76)) that anyone who knows Jira finds their way around agent.dfx.swiss at
once: the same concepts, the same places, the same flows, with an agent that can execute any ticket as the extra. The
order names six parts: a status board with drag and drop; custom statuses and workflows; issue types with a hierarchy
and keys; a backlog and sprints; a timeline; and a query language, reports, dashboards, automation, watchers, time
logging, bulk edit, quick create, keyboard shortcuts and parity of the agent tool.

What exists and is reused (the list with file and line is section 12): captured tasks with `status`, `urgency`,
`assignee_id` and `topic_id` at the hub and `PUT /v1/tasks/{task}/fields` (ADR-107); topics as sealed `topic.profile`;
custom fields, labels, links (`relates`, `blocks`, `duplicates`), the table, grouping, saved views, the history from
audit rows and signed events, and the bulk import (ADR-455); the task overview with list, table and the board of the agent
situations (ADR-108); the task number per organization (`task.number`, ADR-095); content-free notifications; the audit
chain; the bounded scan of [ADR-086](086-volume-resilience.md); the calm building blocks of
[ADR-796](796-calm-pages.md); the navigation tree of [ADR-642](642-every-view-in-one-place.md); the feature switch per
environment of [ADR-871](871-agent-dfx-swiss-the-only-approval-authority.md) §6.

The rules every section keeps:

- **Zero knowledge** ([ADR-003](003-zero-knowledge-hub.md), [ADR-046](046-hub-columns-against-the-visibility-list.md)):
  a hub column holds an ID, a code of a closed list, a number or a time. Every name and every text (of a status, a
  workflow, a type, a sprint, a board, a rule, a filter, a dashboard, a key prefix, a work-log note) is sealed in an
  event the hub cannot open.
- **The hub computes** ([E-58](../KONZEPT.md#e-58)): which transitions a task may take, the progress of children, the
  figures of a board, a sprint and a report, the rank and the key number are computed once, by the hub, and both
  clients show the hub's value. A client computes only over sealed values the hub cannot read (a text search, a label,
  a custom field) and formats.
- **The frontend shows what the database holds** (CONTRIBUTING.md, owner rule of 2026-12-10, binding for `web/`,
  `native/` and the hub routes they read): every value a page shows comes from the hub's answer; the client computes no figure,
  total, count or state of its own and reloads what it shows with the data. So every number and state of the pages
  of this ADR is a field of a hub answer – a count, a sum, a limit that is passed, a day that is overdue, the size
  of a paged list (`total`, "Bounds" below), the number of a part of a list (its live, hidden, archived or
  planned entries) –, every sort of tasks by a hub value is the hub's (the task list's `order`), and the size of
  a list the hub answers whole is that answer's number of rows, as the base's overview takes it
  (`total={items.length}`, `web/src/ui/screens/subscriptions/SubscriptionsScreen.tsx`). The rule keeps the
  encryption design and asks that a case which only a change of what is stored sealed could fix is named for the
  owner: those cases – the numbers a client forms and the sorts it makes over opened sealed values, and nothing
  over a value the hub holds – are the open decision D-906-11.
- **The hub does not delete** ([E-66](../KONZEPT.md#e-66)): a status, workflow, type, board, column, sprint, rule,
  watcher or work log is archived, ended or voided by a time column and stays stored and readable in the history; no
  route of this ADR removes a row. Every table of this ADR has exactly one of the places of 02-data-model.md §2.10 in
  `agent_hub.storage.history`, listed under "Storage of every table" below: `HISTORY` with its trigger
  `<table>_history` where a route overwrites values, the class `kept` where a row only gets columns that are set
  once, `cursor`, `projection`, or append-only.
- **Nothing twice** ([E-67](../KONZEPT.md#e-67)): the figures of the reports are projections of the audit rows the hub
  already keeps, rebuildable from them, not a second log.
- **Additive contracts**: every new field, route, kind, code and table is additive. An older client never asks for the
  new routes and kinds and keeps reading `status` as `todo`, `inProgress` or `completed`; an older hub answers the new
  routes `404` and refuses the new kinds (`kind_not_allowed`), and the clients then say that the hub does not support
  it.
- **Bounds** (ADR-086): every list is paged with the hub's `LIST_MAX`, every configuration object has a maximum, and a
  scan over sealed values is the bounded scan with its count of searched tasks. A paged list of this ADR answers,
  beside its page, `total`: the hub's count of the rows of the whole list under the request's filters (03-api.md
  §4.18, "Paging"), which is what a page shows as the size of that list ("Show all {n}", a count in a summary) –
  never a count of the rows a client has loaded.
- **Parity** ([E-04](../KONZEPT.md#e-04), [E-26](../KONZEPT.md#e-26)): every function has a command of `agent-platform`
  and so reaches the MCP `run`.
- **What this design fixes and what a package settles** (work-management-work-packages.md, rule 16): fixed here
  are the data model, the routes with their request and answer fields, the rights, the audit actions, the event
  kinds, the error codes and the values of `detail.reason`, the bounds, the pages and their routes, the commands
  and their options, the package boundaries and dependencies. Settled by the owning package in its own pull request, which writes the result
  into this ADR and agent-parity.md, are five things: (1) the entry field names of the two history readers (the
  History tab and `task history`); (2) the names of the JSON fields into which a command lifts a part of a
  refusal's `detail`; (3) the field names of a dry run's answer and of a tool error object (for example `topic
  key set`, `topic workflow set`); (4) further audit detail property names beyond those section 11 lists; (5)
  the wording of the catalogs. The parts of a refusal's `detail` that are lifted are fixed by the list "Refusals
  a command opens" of agent-parity.md; only the field names are the package's.

Terms: a **topic** is what Jira calls a project (the user interface term is decision D-906-1). **"Dashboard" names
one thing** (C10): the new page of gadgets (section 7). The page of all tasks, `/o/:org/tasks`, which ADR-108 calls
the task dashboard and Home links as "Dashboard of all tasks", is called the **task overview** here and "All tasks"
in the client – the name of its navigation entry; the package that builds the dashboards changes the label of that
Home link to "All tasks" in both catalogs, so no label of the client says "dashboard" for two things. The
**category** of a status is one of the three existing status codes `todo`, `inProgress`, `completed`. The
**work-management switch** is the feature switch of section 11; while it is off the hub answers every new route of
this ADR `404 not_found` and refuses the new fields of existing routes with `400 request_invalid` (what it keeps
doing whatever the switch says is section 11 item 2).

Rights used below: `org:member`, `org:admin`, `wg:read`, `task:read`, `task:write` as in 03-api.md §3. Three rules hold
in every section:

1. **Configuration** (workflows, issue types, the key of a topic, boards, automation rules) needs `org:admin`
   (decision D-906-2). Configuration changes no task, except where a section says so and names the limit.
2. **A task is changed only with `task:write` on that task.** Planning (sprints, rank, the fields of a task) needs
   `org:member` for the sprint or board and `task:write` on every task it changes. Where one act concerns several
   tasks – completing a sprint, a rule, a change of several tasks at once – the hub changes the tasks the acting
   person may write and leaves the others as they are; the answer's `left` is the number of tasks the person
   **reads** but may not write, never which; a task the person cannot read is left as well and counted nowhere. No
   section
   lets a person, or a rule a person wrote, change a task that person may not write – with two exceptions, both
   configuration by an admin that would otherwise leave tasks in a state that cannot exist: (a) when an admin
   archives a status or gives a topic another workflow, the hub maps the status of every task concerned to a
   status of the same category (section 1 items 12 and 13), since no task can stay in a status that no longer
   exists for it; (b) when an admin starts the keys of a topic, the hub gives every task of the topic its number
   (section 2 item 8), since a topic with keys in which some tasks have none would break "a key for every task";
   the number is a row of `task_key`, no field of the task changes, and the answer names no task the admin does not
   read. A rule acts with the rights of
   the person who last saved it, not as the platform: unlike a session, which acts as the agent of its task
   ([E-72](../KONZEPT.md#e-72), ADR-636) inside one workgroup, a rule would otherwise reach every workgroup of the
   organization.
3. **Nothing reveals a task to a person who cannot read it.** A list, a count, a figure of a board, a sprint or a
   report counts only tasks of workgroups the caller reads. The hub writes a notification about a task only for a
   recipient who reads that task at that moment; anyone else named as a recipient is skipped. A run of a rule is
   listed only to a person who reads its task; runs on other tasks are not listed and not counted. Every `left`,
   `moved` and `to_backlog` of an answer counts only tasks the caller reads.

   A request that names a task the caller cannot read – as the task itself, as a parent, an anchor of a rank, an
   item of a list, or as a task ID inside a `where` tree (`parent = <id>`, `childrenOf(<id>)`, `linkedTasks(<id>)`)
   – is answered exactly like one that names a task that does not exist (`404 not_found`, or `400
   request_invalid` with the pointer where the ID stands in a body; in a `where` tree the clause matches nothing in
   both cases), so no route tells the two apart.

   **Three narrowings make this rule hold without special cases** – each gives up a generality the order does not
   ask for, and each removes exceptions that earlier drafts of this design had to record:
   - **A hierarchy lives in one workgroup** (section 2 item 3; open decision D-906-8): a parent and its children are tasks of the same
     workgroup. Reading is a right on a workgroup (`wg:read`), so whoever reads a task reads its parent, its epic
     and all its children. Nothing of the hierarchy can therefore tell of a task the reader cannot read: the
     `parent_id` in the row, the epic of a swimlane, the progress over the children, a type change the children
     forbid, the condition `children_completed`, the trigger `children.all_completed`, the bound of 500 children,
     a topic move with its sub-tasks – all are judged over tasks the caller reads. An epic may still hold stories
     of other *topics* (topics cross workgroups; a tree does not).
   - **Configuration never depends on which tasks exist**: archiving a status always names its `move_to`, a change
     of a topic's workflow maps every live status of the old workflow, whether a task holds it or not, and neither
     is bounded by the number of tasks (section 1 items 12 and 13); the default status of a category is fixed when
     the workflow is created (section 1 item 2), so no edit of configuration moves a task without a row that says
     so.
   - **A rule names no task** (section 8 items 3 and 4; open decision D-906-9, which also covers the missing
     condition over blocking tasks, section 1 item 7): its conditions, its actions and the record of its runs
     hold statuses, types, sprints, people and codes, never the ID of a task other than the task of the run. So a
     rule, which every member reads, carries no trace of a task.

   **Three recorded exceptions – the complete list.** Each reveals one bare fact about tasks the caller may not
   read, never an ID, a title, a key, a status, a text or a list:
   - *The rank.* `task.rank` is one order over all tasks of an organization (section 3 item 1), so the rank a
     reader sees on a task depends on tasks the reader may not read: the gaps between two ranks, the length of a
     rank after many moves in one place, a spread that rewrites ranks, and a new task's rank after the
     organization's last tell that other tasks exist and roughly where they stand in the order – no ID, no count
     and nothing else of them. The reason: a board, a backlog and a sprint span the workgroups of their topic, and
     a person must be able to put a card of one workgroup above a card of another; a rank per workgroup could not
     store that order and would make every board over two workgroups a merge with no say for the person. The
     existing orders of the lists (`#<number>`, creation time) carry the same trace today.
   - *A bound over a sprint or a rule.* A sprint spans the workgroups of its topic, and its bound of 1 000 tasks
     (`413 quota_exceeded`) is counted over all of them, as is the `to_backlog` of a completion into a sprint that
     reaches the bound; the hub's throttling or disabling of a rule counts runs the viewer may not read (section 8
     item 8). Each says that a bound was reached and nothing else; a bound per reader would be no bound.
   - *Running numbers.* A key number, like the existing `#<number>` of an organization (ADR-095), is the next of a
     counter over all tasks of the topic, so a number tells how many tasks were numbered before it, and `GET
     …/keys/{number}` answers `404` alike for a number never given and for one of a task the caller cannot read. No
     route answers a counter itself: the read of a topic's configuration says only whether its keys were started,
     and the start of the keys answers only how many of the caller's named items it adopted.

**Per-reader figures are never part of the shared task row.** The hub sends one `task_row` per task as a live frame
to every browser that reads the task (`src/agent_hub/tasks/fields.py`, `src/agent_hub/sessions/effects.py`), so a
`task_row` holds only what is the same for every reader: the task's own columns, `watchers` (the number of open
watchers, a count of people, not of tasks) and `epic_id` (the task's epic, derived from its parents when the row
is answered and the same for every reader, because a tree lives in one workgroup; section 2 item 5). What depends on the reader stands in a second object, **`task_reader`**
`{task_id, watching, overdue, children {total, todo, inProgress, completed, points_total, points_completed},
time_children {original, remaining, spent}}`: whether this caller watches, whether the task is overdue on the
caller's day (section 5 item 1), and the figures the hub computes over the task's
children when it answers. (The children are in the task's workgroup and so the same for every reader of the task;
they stand here and not in the row because they are computed on reading and a frame of a child does not resend its
parent's row.) It is answered beside the row in `GET /v1/tasks/{task}` and, as `readers: [task_reader]`, in the
answers of the task list, the board view and its column pages, the backlog and the timeline –
and never in a frame. **A frame makes the reader a client holds stale, and a client shows no stale reader:** when a
frame arrives for a task a page shows – on the task page or as a row or card of a list – or for a child of a parent
it shows, the page reads its readers again before it shows a per-reader figure of that task again (the children's
progress and sums, the overdue mark, "watching"); until the answer is there the figure of that task is shown as
loading, never as the value read before, and a failed read is shown as failed. **The re-read is bounded per page,
not per task, by the base's throttle:** it runs through `throttled` of `web/src/core/attention/load.ts` with its
window `SUMMARY_MS` (one second) – the helper behind `refreshSummary`, the refresh of the attention counters: a
call inside the window is answered by one load at its end (section 12, "Reused"; no second window is added). So a burst of frames – a bulk edit, a sprint
completion, a spread of ranks, the job of a workflow change – costs a page one repetition of its reads per window: the page
repeats the list reads it has made – every loaded page of every list request it shows, each of which answers
`readers`: one per readable workgroup on the task overview, one per column or list it has opened on a board or a
backlog, and each page loaded with "Load more" –, and only the task page reads `GET /v1/tasks/{task}`. The cost
is therefore bounded by what the page has loaded, not by the number of frames or of tasks changed, and a task on
a later page gets its reader like one on the first; a figure shows as loading until the read that answers its
task is there. A page also reads its list, and with it its readers,
again on every round of the live channel (`useLiveReload`, `web/src/ui/hooks/useLiveReload.ts`: after a
reconnect or a resync, when frames were not replayed). No frame arrives when the reader's day turns: `overdue` on
a page left open past midnight stays as it was read until the page's next read, which is accepted. The object and the answer
fields come with the first package (the switch and the extension points, WM-01), empty but for `task_id` and filled
through a discovered extension point; each part is added by the package of its data, so none waits for another:
`children {total, todo, inProgress, completed}` with the hierarchy (WM-03), its two point sums with the points
(WM-07), `overdue` with the dates (WM-09), `watching` with the watchers (WM-16a), `time_children` with the time
(WM-16b). **A parameter of the reader belongs to the mechanism, not to a route:** as WM-01 built it
(`agent_hub/tasks/reader.py`, pull request #914), a field is a function `field(connection, user, tasks)` and
cannot read a request parameter. WM-09 extends the extension point for `overdue`: the reader's request options –
the query parameter `tz` – are declared once, as one dependency of `agent_hub/tasks/reader.py`, become a required
argument of `reader.readers()` and are passed to every field function. A route answers `reader` or `readers`
only through `reader.readers()`, so every such route takes `tz`, whichever package built it and whenever it was
merged, and no package of a route owns the parameter. **There is no children
route:** the children of a task are the task list of its workgroup with the filter `parent` (one request, because
a tree lives in one workgroup), and their progress is this object.

**Storage of every table** (02-data-model.md §2.10; the catalog test of that section and the planned test
WM-HUB-nodelete read this list):

| Place | Tables | Why |
|---|---|---|
| `HISTORY`, trigger `<table>_history` (`hub.keep_row()`) | `workflow` (`version`, `archived_at`, `archived_by`), `workflow_status`, `workflow_transition`, `resolution`, `topic_workflow`, `issue_type`, `topic_type`, `board`, `board_column`, `sprint`, `automation_rule` | a route overwrites values of a row (a position, a flag, a limit, a rule's structure, an archive mark that can be taken back); the old values go to `hub.row_history` |
| `HISTORY`, already there | `user_settings`, `notification`; `task`, with every new column of this ADR that holds a value of the task watched | the new columns of `user_settings` are kept by its trigger. `task_history` today watches only the move marks; **each package adds a history trigger of its own on `task` that watches its new columns** (`task_history_<area>`, `hub.keep_row()`; a table may have several, as `credential` and `device` have) – `status_id`, `resolution_id`, `issue_type`, `type_id`, `parent_id`, `color`, `rank`, `sprint_id`, `points`, `start_date`, `due_date`, `estimate_seconds`, `remaining_seconds`, and the existing `topic_id`, which a trigger of this ADR can now overwrite (section 2 item 9) – so that every overwrite of one of them, by whatever path (a route, the hub itself, a rule, a job, a spread of ranks, a work log that lowers the remaining estimate, a trigger, the code of a previous release), leaves the old value in `hub.row_history`. `status_at` is not watched: it is the time of the last change of `status` or `status_id`; the times before it are those of the audit rows of the status changes (every release audits a status change of its routes) and, for a repair by a trigger, of the `row_history` row that keeps the overwritten `status_id` |
| class `kept` | `workflow_change` (`done_at` set once), `task_key` (`ended_at` set once), `board_column_status` (`ended_at` set once), `automation_event` (`processed_at` set once), `task_offer` (`answered_at`, `answer`, `answered_by` set once together), `task_watcher` (`ended_at`, `ended_by` set once together), `work_log` (`voided_at`, `voided_by` set once together) | the hub never deletes the row and never overwrites a value: it only sets columns that were NULL, once; a further change is a new row |
| class `cursor` | `topic_key_counter` | a position, like `task_counter` |
| class `projection` | `work_status_change`, `work_sprint_change` | rebuilt from the append-only audit chain |
| append-only [AO] | `automation_run`, `task_mention` | the writer may only insert |

**Who changed what** is the audit chain, as for every task field today, and each change of a new task column writes
its audit row on the task it changes – one row per task, also where one act changes several:

| Change | Audit row, per task |
|---|---|
| a field set by the fields route, by a person or a rule | `task.fields` with the new values (the old ones are in `row_history`); a rule's row names the rule and the run. A change into a `completed` status also writes what the fields route writes for it today: `task.close` (`by: "user"`; for a rule `by: "rule"` and the run) and the `session.stopping` / `session.stopped` rows of the sessions it stops. A change out of `completed` writes `task.fields` alone, as today |
| a status change of the hub itself made by this release (the row "by its own paths" below); the job of a workflow change; a status archived with `move_to` | `task.fields` with `system: true`, `reason: workflow_change` or `reason: status_archived` |
| a move to another topic, for the task and for each sub-task that moves with it | `task.fields` with the topic and every field the move changed; `task.key` for the ended and the new key |
| a sprint completed or a future sprint archived: each open task moved to the backlog or to another sprint | `task.fields` with `sprint_id` and `reason: sprint_complete` or `reason: sprint_archived` |
| a parent planned into or out of a sprint: each sub-task that follows | `task.fields` with `sprint_id` and `reason: parent_sprint` |
| a rank set by a person (one task or several) | `task.rank` with the rank before and after |
| a spread of ranks | no audit row per task – nobody acted and no order changes; the overwritten rank of each of the up to 200 tasks is kept in `row_history` by the watched column |
| logged work that changes the remaining estimate; a voided log whose request sets it | `task.worklog` / `task.worklog_void` with `remaining_before` and `remaining_after` |
| the start of a topic's keys; a key given to a new task | `task.key` with the number |
| a status change of the hub itself by its own paths (first prompt, close, reopening; section 1 item 10), **made by this release** | `task.fields` with `system: true` and the status before and after, `task.close` as today; `status_id` and `resolution_id` become NULL with it. The actor of the `task.fields` row is the one the base's rows have: for a first prompt and a reopening prompt the person of the prompt, who is the actor of the base's `task.fields {status: inProgress}` (`_start_progress` of `src/agent_hub/tasks/service.py`); for a close the actor of its `task.close` row. `system: true` does not replace that actor: it says that the hub's own path made the change and not a request to the fields route, so no transition was named and no condition checked |
| the same change **made by a statement of a previous hub release** run on the new schema | as that release audits it, and nothing of this design beside it: for a first prompt and a reopening prompt `task.fields {status: inProgress}` with the person of the prompt as actor and without `system` (`service.py`, `_start_progress`); for a close `task.close` alone (`service.py`, `close`; `src/agent_hub/tasks/completion.py`). The trigger `task_status_sync` keeps `status_id`, `resolution_id` and `status_at` in step, and every overwritten value is in `row_history` by the watched column |
| a repair by a trigger for a writer that does not know this design (section 2 item 9): a `status_id` that is not a live status of the task's workflow and category set to NULL, a resolution on a task that is not completed cleared, a sprint of another topic cleared, the topic of a sub-task set to its parent's | no audit row of its own – the statement is audited by the release that issued it, as that release audits it; every overwritten value is kept in `row_history` by the watched column. The routes of this ADR make the same changes themselves, with their audit rows, before a trigger has anything to repair |

**Every change of a task column, by its cause** (the sweep this table answers: no trigger and no configuration write
changes a task column that is not in it):

| Cause | Task columns it can change | Whose tasks | Recorded as |
|---|---|---|---|
| the fields route, a rule's action, a bulk edit | the fields named – the existing `status`, `urgency`, `assignee_id`, `topic_id` and the new ones –; **`last_activity_at`**, which `fields.update` raises on every change (`GREATEST(last_activity_at, now)`, `src/agent_hub/tasks/fields.py`); with a status change also `status`, `status_id`, `resolution_id` and `status_at`; with a type change away from the level epic also `color` (set to NULL). **A change into a `completed` status closes the task, as the fields route does today** (`src/agent_hub/tasks/fields.py`, `update`: `close_task`, `stop_sessions`, then the audit rows): the close state `state`, `state_reason`, `state_at`, `closed_at`, `completed_by` and `last_activity_at` (set to the time of the close by `close_task`, `src/agent_hub/sessions/taskstate.py`), a row of `task_transition`, and every live session of the task is stopped. **A change out of `completed`** reopens it without an agent: the same close-state columns (`state` idle, `closed_at` and `completed_by` NULL) and a row of `task_transition`; no session is touched | tasks the person (the rule's author) may write | `task.fields` per task, naming every changed field. On completing also `task.close` (`by: "user"` for a person, `by: "rule"` with `rule_run` for a rule, section 8 item 6) and one `session.stopping` or `session.stopped` per live session, with the same actor – all three as the base writes them. A reopening has no audit action of its own on the base and gets none: its row is the `task.fields` row with the new status |
| the hub's own status changes (section 1 item 10): the first prompt of a captured task, a close, a reopening – by this release or by the code of a previous one | what the base writes, and the new columns with it. **A first prompt of a captured task** (`add_prompt` of `src/agent_hub/tasks/service.py`: `_start_progress`, then the new main session and `refresh_task`): `status` (`todo` → `inProgress`), `state`, `state_reason`, `state_at`, `last_activity_at` and a row of `task_transition`. **A prompt that reopens a closed task:** the same, and `closed_at` and `completed_by` become NULL (`_write_state`), `status` leaves `completed`. **A close:** the close state of the first row, with `last_activity_at`. New with each: `status_id` (NULL), `resolution_id` (NULL), `status_at` (through the trigger). (What the base's prompt path writes for a capacity move – `moved_at`, `move_after_turn` – is no part of this design and unchanged.) | the task of the prompt, close or reopening | **by this release:** `task.fields` with `system: true` (the actor as on the base: the person of the prompt, or the actor of the close) and `task.close` (as today). **By a statement of a previous release:** as that release audits it – `task.fields {status: inProgress}` without `system` for a first prompt and a reopening prompt, `task.close` alone for a close –; the trigger `task_status_sync` writes the new columns and the old values are in `row_history` (the table above) |
| a migration of this design | `rank` and `status_at` of the tasks that exist (backfill); the defaults of the new columns | every task | the migration itself (schema change; no audit row, no person acted) |
| a status archived with `move_to`; a topic given another workflow (the job) | `status_id` (and `status_at` with it); for a task in a default status under a workflow change `status_at` alone – its `status_id` stays NULL (section 1 item 13) | a status archived: every task that holds the status; a workflow change: every task of the topic whose effective status changes – the tasks with a mapped status and the tasks in a default status (`status_id` NULL) –; both in every workgroup – rule 2, exception (a) | `task.fields` with `reason` and the effective status before and after, per task |
| a sprint completed, a sprint archived, a board archived with its future sprints | `sprint_id` | tasks the caller may write; the others keep their value | `task.fields` with `reason` per task |
| a parent's sprint set | `sprint_id` of its sub-tasks, by the one rule of section 4 item 2 (the parent's sprint while that is `future` or `active`, else NULL; a completed sub-task in a closed sprint is not touched) | as far as the caller may write them | `task.fields` with `reason: parent_sprint` |
| a sub-task created, or given another parent | `sprint_id` of that sub-task, by the same rule (a completed sub-task in a closed sprint keeps it) | the sub-task of the request | the `task.create` or `task.fields` row of the request, naming `sprint_id` |
| an automatic watcher (creator, assignee, mention, a rule's `add_watcher`); an offer ended by a start | none (rows of `task_watcher`, `task_offer`) | – | `task.watch` with its `source` and the watcher's `user_id`; `task.offer_answer` |
| a task moved to another topic by the route | `topic_id`, `status_id`, `sprint_id` of the task and its sub-tasks; their keys (rows of `task_key`) | all or none, the caller writes all | `task.fields`, `task.key` per task |
| the start of a topic's keys | none (rows of `task_key`) – rule 2, exception (b) | every task of the topic | `task.key` |
| logging or voiding work | `remaining_seconds` | the task of the log | `task.worklog`, `task.worklog_void` |
| a rank request; a spread | `rank` | tasks the caller may write; a spread up to 200 neighbours, order unchanged | `task.rank`; a spread: `row_history` only |
| the trigger `task_status_sync` | `status_id` (to NULL), `resolution_id` (to NULL when `status` is not `completed`), `status_at` | the task of the statement | "a repair by a trigger" in the table above; `status_at` is no repair but the time of the change the statement made |
| the triggers `task_sprint_topic`, `task_subtask_topic` | `sprint_id` (to NULL); `topic_id` of sub-tasks | the task of the statement; its sub-tasks | "a repair by a trigger" in the table above |
| the triggers `task_rank_assign`, `task_key_assign`, `task_tree_workgroup` | `rank` of a new task; none (rows of `task_key`); none (it refuses a parent or child of another workgroup) | the inserted task, or the task whose topic or parent changes | `task.create`; `task.key`, written by the route of this release that inserts or moves the task – a trigger writes no audit row, so a key the trigger gives to a task that the code of a previous release inserted or moved has no `task.key` row, and the kept `task_key` row (`assigned_at`, and `ended_at` of the key it ends) is its record; – |
| the jobs `work.automation` and `work.due` | none of their own: a rule's actions are the first row; `work.due` writes notifications and events | – | – |
| archiving or restoring an own type, a resolution, a workflow, a board, a column or a rule; editing a workflow's transitions, a default status's name or position, a board, a rule, a topic's types; unarchiving a sprint; answering an offer; watching; a mention | none | – | the audit row of the configuration or act |

**`last_activity_at` – one rule.** On the base the column is the time of the task's latest activity – the default
order of the task lists and of the start page (ADR-108) – and it "follows every prompt and transition"
(decisions/HUB-09.md). Three writers of the base touch it, and this design keeps exactly them: **`fields.update`
raises it on every change of a field** – the fields route, a rule's action, each task of a bulk edit, a topic
move by the route (first row); **a close sets it** (`close_task`); and **`refresh_task` raises it on every
session change of a task that is not closed, and of a closed task only when the change reopens it**
(`src/agent_hub/sessions/taskstate.py`: a closed task is left alone unless `reopen`) – every prompt and every
session transition of an open task, among them the first prompt of a captured task and the start of an agent
that ends an open offer, and a prompt that reopens a closed task (`add_prompt`); a session change on a closed
task that does not reopen it leaves the column as it was. **The new paths of this design that go through none of the three do not touch it:**
not a rank request or a spread (an order a person sets must not reorder the
lists by activity), not a sprint start, completion or archive and not the sub-tasks that follow a parent (one
act over many tasks is no activity on each of them), not the job `work.workflow_change` or an archived status
(configuration), not a work log or its void, a watcher or a mention (as a link on the base does not), not the
start of the keys, not a migration's backfill and not a trigger's repair.

**The existing columns of `hub.task`** (the table as the base's migrations build it), each named so that none is
written unseen: the fields route's function writes `status`, `urgency`, `assignee_id`, `topic_id` and
`last_activity_at`; a change into or out of `completed` also `state`, `state_reason`, `state_at`, `closed_at` and
`completed_by` (first row); a prompt writes `status`, `state`, `state_reason`, `state_at`, `last_activity_at` and,
when it reopens, `closed_at` and `completed_by` (second row), as on the base. **No new path of this design
writes** `id`, `org_id`, `wg_id`, `owner_id`, `created_at`,
`number`, `placement_device_id`, `placement_vm_id`, `github_identity`, `model_consent`, `agent_profile`,
`analysis`, `request_operation_id`, `model_id`, `moved_at` or `move_after_turn`; the base's own writers of these
(placement, the choice of a model or an identity, a capacity move on a prompt) stay as they are.

The test WM-HUB-causes (07-testing.md §2.6) is written against exactly these rows: every row is a case, and a
change of a task column outside its row – an existing column included – fails the test.

The projections of section 7 are rebuilt from exactly these rows (the status and sprint rows, the rows of points and
of the time estimates, and the two work-log rows), which is why a change of several tasks is never one row for all.

## Decision

### 1. Workflows and statuses

**Context.** `hub.task.status` is one of three codes; `PUT /v1/tasks/{task}/fields` sets it; `completed` closes the
task and the trigger of `0044_captured_tasks` keeps closed ⇔ completed (ADR-107 §1). The hub itself moves `todo` to
`inProgress` with the first prompt and to `completed` with a close. There are no own statuses, no transitions and no
resolution.

**Decision.**

1. **The status code becomes the category.** `task.status` keeps its three codes and its meaning for every existing
   reader; it is now the *category* of the task's status. A **status** is a row of a workflow with an ID, a category
   and a position; its name is sealed.
2. **Tables** (hub; names, types and defaults in 02-data-model.md §2.4.6):
   - `workflow` (`id`, `org_id`, `version`, `created_by`, `created_at`, `archived_at`, `archived_by`);
   - `workflow_status` (`id`, `workflow_id`, `org_id`, `category`, `position`, `category_default`,
     `archived_at`). **Every workflow has exactly three default statuses, one per category, created with the
     workflow and fixed for good:** `category_default` is set when the workflow is created and never changes, a
     default status is never archived (its name and position can change), and so a workflow always has a live
     status in each category. There is no separate "initial" status: **a new task stands in the default status of
     the category it is created in** – a captured task in the default of `todo`, a task created with its agent
     (`POST /v1/tasks` with its first prompt, ADR-107 §5; `agent_hub/tasks/service.py` creates it `inProgress`) in
     the default of `inProgress` –, which is what `status_id` NULL with that `status` means (item 4): one
     concept, not two;
   - `workflow_transition` (`id`, `workflow_id`, `org_id`, `from_status_id` NULL = from every status, `to_status_id`,
     `conditions`, `position`, `archived_at`): one live transition per pair; it carries `org_id` so that every row
     of a workflow is exported with its organization by its own column;
   - `resolution` (`id`, `org_id`, `position`, `created_by`, `created_at`, `archived_at`): **the resolutions are a
     list of the organization, not of a workflow** (item 8);
   - `topic_workflow` (`topic_id`, `org_id`, `workflow_id` NULL, `change_pending`, `updated_by`, `updated_at`): the
     workflow of a topic, and `workflow_change` (`id`, `org_id`, `topic_id`, `from_workflow_id`, `to_workflow_id`,
     `mapping`, `requested_by`, `requested_at`, `done_at`): every change of it (item 13); how many tasks a change
     moved is the number of its audit rows, not a column;
   - `task.status_id` NULL → `workflow_status`, `task.resolution_id` NULL → `resolution`, `task.status_at`.
3. **The default workflow is built in and has no rows.** A topic without `topic_workflow.workflow_id`, and every task
   without a topic, uses it: the three statuses are the three categories (`status_id` NULL; they are its three default statuses and
   it has no others), every transition is
   allowed and there is no condition. The resolution "Done" is built in for every workflow (`resolution_id` NULL,
   item 8). Their names come from the
   message catalogs as today (Offen / In Arbeit / Erledigt). **Existing tasks migrate without a data change:** every
   existing row has `status_id` NULL and keeps its `status`.
4. **`status_id` NULL is the default status of the category – the one stored form of it.** In a topic with an own
   workflow a task whose `status_id` is NULL stands in the workflow's default status of its `status`; a task in a
   default status is always stored with NULL, never with that status's ID (the route writes NULL for it), so each
   state has one stored form. The API speaks in IDs all the same: `task_row.status_id` is the **effective** status –
   the ID of the default status where the column is NULL, null only under the built-in default workflow – and a
   request may name a default status by its ID.
   **One trigger keeps this valid for every writer, and it only repairs** – it never needs to know what a statement
   "meant": `task_status_sync` (BEFORE INSERT OR UPDATE) looks at the row as it would be stored and, when `status`,
   `status_id` or `topic_id` differ from the old row (or on insert), sets `status_id` to NULL unless it names a
   status that (a) has the category `status`, (b) belongs to the workflow of the task's topic, (c) is not a
   default status and (d) is not archived. (So a task that still holds an archived status while the job of item 12
   has not reached it, and is moved to another topic meanwhile, lands in the default status of its category; the
   job moves the tasks it finds with the archived status and touches no other.) A value that is valid stays, whoever wrote it: a move between two topics that share a workflow
   keeps the status; a writer that knows only `status` (the previous hub release, the import, the trigger of
   `0044_captured_tasks`) ends in the default status of the new category; a topic change to another workflow
   ends in the default status of the same category unless the statement set a status of the target workflow. (While
   a change of the topic's workflow is pending, a status of the old workflow counts as belonging – the job has not
   reached the task yet, item 13.) The same trigger sets `resolution_id` to NULL when the row's `status` is not
   `completed`, and sets `status_at` to the time of the statement on insert and whenever `status` or `status_id`
   changes. `status_at` holds only the last such time; the earlier ones are the times of the audit rows of the
   status changes, which every release writes for its routes, and of the `row_history` row of a repair.
5. **Sealed names**: org-scope event kind **`workflow.profile`** (header `ref` = the workflow ID, `wg` and `task`
   empty, author a user, right org admin, `device_pull: false`), body `{name, statuses: {<status id>: <name>},
   transitions: {<transition id>: <name>}}`; names 1–60 characters on one
   line, unique per kind within the workflow by the rule of case of ADR-455 §2. The newest verified event of a `ref`
   wins; a body is used only when it is read completely. A status the newest profile does not name shows as "Status
   without a name" with its category colour, never as an ID.
6. **Transitions are enforced by the hub**, in the transaction that changes the status, under the row lock of the
   task. A status is changed by the one route that changes the fields of a task, `PUT /v1/tasks/{task}/fields`
   (`task:write`), with `status_id` (or `status`, item 9) and optionally `transition_id` and `resolution_id`; there
   is no second route for it. `transition_id` says which transition is taken where two lead to the same target –
   one from the task's status and one from every status, which may carry different conditions; without it the hub
   takes the one from the task's status, else the one from every status. It has no meaning at creation. Refusals: `409 transition_not_allowed` (no live transition leads from the task's
   status to the target; `detail.allowed` lists the transitions that do) and `409 condition_failed`
   (`detail.conditions` lists the failed condition codes). `GET /v1/tasks/{task}/transitions` (`task:read`) answers the
   transitions the task may take now, each with `to_status_id`, `category` and the conditions that fail for the caller
   (`blocked_by`), so no client evaluates a condition. A request that changes the status and other fields is applied
   whole or not at all.
7. **Conditions** are a closed catalog of codes the hub evaluates over IDs, codes and numbers:
   `assignee_required`, `resolution_required`, `points_required`, `due_date_required`, `children_completed` (every
   child is in a `completed` status), `no_agent_working`
   (the task's attention category is not `working`) and `actor_in` with a list of `assignee`, `owner`, `admin`. A
   transition holds at most 8 conditions. The one condition over other tasks is over the children, which the
   caller reads (a tree lives in one workgroup), so `blocked_by` tells the caller nothing they cannot see. **Not in
   the catalog: a condition over the tasks that block this one.** A `blocks` link may lead into a workgroup the
   caller cannot read, and a refusal would tell of an open task there; the order asks for conditions "for
   example", and the timeline already marks a late dependency (section 5).
8. **Resolution.** The resolutions are one list per organization: `resolution` rows with sealed names (org-scope
   kind **`resolution.profile`**, `ref` = the resolution ID, org admin, `{name}`), read with `GET
   /v1/orgs/{org}/resolutions` (org member) and edited with `PUT …/resolutions/{resolution}` (`position`; a
   client-chosen UUIDv7) and `POST …/archive`, `…/unarchive` (org admin); at most 20 live. Every workflow offers
   all of them, and the built-in resolution "Done" always exists and is `resolution_id` NULL – in every workflow,
   so NULL on a completed task has one meaning everywhere; **NULL is "Done" only while the task is completed** –
   on a task that is not completed NULL means that it has no resolution, and every reader (the row, the
   history, a query, a report) shows it so. Entering a `completed` status sets `resolution_id` to
   the one the request names (a live resolution, else `400 request_invalid` `/resolution_id`), else NULL; leaving
   `completed` clears it (the route does, and the trigger of item 4 does for every other writer); a
   `resolution_id` for a task that is not completed is `400`. **A resolution is no property of a workflow, so no
   change of configuration touches it:** a task keeps its resolution when its topic or its topic's workflow
   changes, and an archived resolution stays on the tasks that hold it and is offered no more, like an archived
   type – archiving it changes no task. (Narrowed from resolutions per workflow: that needed a mapping of
   resolutions in every workflow change, a `move_to` for an archived one and a default per workflow, each of which
   changed tasks an admin may not write.) Closed ⇔ `completed` stays: entering a `completed` status closes the task as
   `PUT …/fields {status: "completed"}` does today, leaving it reopens the task without an agent.
9. **`PUT /v1/tasks/{task}/fields` stays compatible.** `status: <code>` means "move to the default status of that
   category": a task already in that category is unchanged (`200`); otherwise the hub applies the move as a
   transition with the same checks and refusals. With the default workflow that is exactly today's behaviour. Views,
   the import (`task import` writes `status`) and the counts by status (`by_status`) keep reading the category.
   **Older clients:** the two new refusals can reach a client from before this ADR only for a task of a topic to
   which an admin assigned an own workflow; with the default workflow the route never answers them. Such a web client
   does not know the codes and shows its sentence for an unknown refusal with the code (the fallback of the error
   catalog, 06-web.md §2.5), changes nothing and can repeat with another status; no stored data depends on the
   client knowing the code. **The agent tool reports a refusal of the hub in its existing form**
   (`src/agent_platform/hub.py`, `refused`; `PlatformError.to_json` of `errors.py`): `{"ok": false, "error":
   "hub_refused", "hub_error": <the hub's code>, "status": …, "next": …}`; the refusal's `detail` is kept on the
   error and never printed, and a command that needs a part of it lifts that part into a named field, as
   `tickets.py:552` and `tasklinks.py:120` do – the refusals of this design whose `detail` a user needs are the
   list "Refusals a command opens" of agent-parity.md, "Work management (planned)": the parts are fixed there, and every
   command that can meet such a refusal lifts its part; only the names of the fields are the owning package's
   (package rule 16). The three new codes are
   added to the tool's closed list `HUB_ERROR_CODES` (`src/agent_runner/sync/codes.py`) by the package of each
   (WM-02, WM-03). **An older agent tool** has none of this: a verified refusal with a code outside its closed
   list is to it an answer it cannot use (`src/agent_runner/sync/http.py`), printed as `hub_refused` with
   `reason: "response_invalid"` and no `hub_error`; a refusal with a code it knows (`conflict`, `forbidden`,
   `request_invalid`) it prints with `hub_error` alone, without the lifted fields. It changes nothing either
   way.
10. **The hub's own status changes always apply.** The first prompt of a captured task (`todo` → `inProgress`), a
    close (→ `completed`, resolution "Done") and a reopening follow facts that have happened; they move the task to
    the default status of the target category without a transition or condition check and are audited by this
    release as `task.fields` with `system: true` (the actor stays the one of the base's row; a statement of a
    previous release is audited as that release audits it – Context, "Who changed what"). **The hub's own close paths bypass the conditions:** `POST
    /v1/tasks/{task}/close` and a task booked as done by `task.complete` (and by the pull requests it opened)
    complete a task without `resolution_required`, `assignee_required` or any other condition of its workflow
    being checked. The facts: these are the hub's existing close paths (ADR-107, ADR-387;
    `src/agent_hub/tasks/service.py` `close`, `src/agent_hub/tasks/completion.py`), and checking them would
    change today's behaviour of every task with an agent. The conditions bind the status change through the
    fields route (item 6). Whether the bypass stays is the open decision D-906-10. They write `status` with `status_id` NULL and `resolution_id` NULL (the
    built-in "Done" for a close; a reopening has none) – exactly what the code of a previous release writes. That
    is valid in every workflow
    (item 4), so they also apply while a change of the topic's workflow is pending (item 13): the task then stands in
    the default status of its category in the old workflow before the job reaches it and in the new one after, and
    the job maps only tasks that still hold a status ID of the old workflow.
11. **The agent's own state stays separate.** The task state, the attention record and the status mark (ADR-108) are
    unchanged and never derive from a workflow status; a status never starts or stops an agent except through the
    existing close. Both are shown: the status lozenge and the status mark.
12. **Editing a workflow.** `PUT /v1/orgs/{org}/workflows/{workflow}` (org admin) takes the full structure and
    `expected_version` (`409 conflict` with `detail.version` when another change came first). The IDs of the
    workflow (in the path) and of its statuses and transitions (in the body) are client-chosen
    UUIDv7; the body gives every stored value – a status its `category`, `position` and, in the request that
    creates the workflow, `category_default` (exactly one per category, else `400`); a transition its
    `from_status_id`, `to_status_id`, `conditions` and `position` –, `org_id`, `version`, `created_by` and the
    times are the hub's. **Set once:** a status's `category` and `category_default` and a transition's two ends
    (`400 request_invalid` for a change): tasks and audit rows name them, and a task with `status_id` NULL stands in
    the default status, so a default that could change would move tasks without a row that says so. A status or
    transition of the stored version that the body omits is refused (`400 request_invalid`); it is archived by
    `archived: true`; a default status cannot be archived (`400`). **Archiving a status always names `move_to`** (a
    live status of the same category that stays live; without it `400 request_invalid`), whether a task holds the
    status or not – so the request, its refusals and the dialog are the same for every admin and tell nothing
    about tasks the admin cannot read. The hub does not count the tasks and bounds nothing by them: it archives the
    status in the request and records, for every topic that uses the workflow, a `workflow_change` from the
    workflow to itself with the mapping `{status: move_to}`; the job of item 13 moves the tasks that hold the
    status, in every workgroup, exactly as for another workflow (audit rows with `reason: status_archived`, the
    same `change_pending`, the same hook of item 15). **One change at a time:** a `PUT` that archives a status while
    a topic that uses the workflow has a change pending is `409 conflict` (`detail.reason` `workflow_change`), as
    is a second change of a topic's workflow. The same refusal covers the workflow a pending change leaves: while
    a change from workflow A to workflow B is pending for a topic, A counts as in use by that topic – a `PUT` that
    archives a status of A and `POST …/archive` of A itself are `409 conflict` with the same reason, until the job
    is done. `POST …/archive` and `…/unarchive` archive a workflow no topic uses
    (`409 conflict` otherwise) and take the archive back; an archived status or transition comes back with
    `archived: false` in a `PUT`. **One live transition per pair holds for a restore too:** `archived: false` for
    a transition while a live one exists for the same `from_status_id` and `to_status_id` is `409 conflict`
    (`detail.reason` `transition_exists`) and nothing changes; the page says "A transition between these statuses
    exists already" and offers to edit that one.
13. **Assigning a workflow to a topic.** `PUT /v1/orgs/{org}/topics/{topic}/workflow` `{workflow_id | null, mapping}`
    (org admin): `mapping` names, for **every live status of the old workflow that is not a default status** –
    whether a task of the topic holds it or not –, a live status of the same category of the new one; a missing or
    a wrong one is `400 request_invalid` with the pointer. The three default statuses are not in the mapping: a
    task in a default status (`status_id` NULL) stands in the default status of the same category afterwards, by
    the meaning of NULL, and the built-in default workflow has only those three, so its mapping is empty. A
    resolution is not mapped: it is the organization's (item 8).
    The dialog therefore needs only the two workflows, which every member reads, and the request never depends on
    tasks the admin cannot read. A further change of the same topic while one is pending is `409 conflict`
    (`detail.reason` `workflow_change`). The hub records the change (`workflow_change`) and a job
    `work.workflow_change` moves the tasks in batches of 500 outside the request; until it is done
    `topic_workflow.change_pending` is true and a person's or a rule's change of the status of one of the topic's
    tasks is refused with `409 conflict` (`detail.reason` `workflow_change`); the hub's own changes of item 10 apply.
    **What the job writes:** for every task of the topic whose effective status changes – a task with a mapped
    status gets the new `status_id`; a task in a default status keeps `status_id` NULL and now stands in the new
    workflow's default status – one `task.fields` audit row with `reason: workflow_change` and the effective status
    before and after, and `status_at` (set by the trigger where the column changes, by the job where it stays
    NULL). It writes no other column of a task: not the category, not the resolution, not the sprint. So no task
    changes its status without its audit row, and the projections of section 7 follow. This is configuration that changes
    tasks: it maps the status of every task of the topic, in every workgroup, because a task cannot stay in a status
    of a workflow its topic no longer has; it changes nothing else of a task and keeps each task's category, and the
    answer and the audit rows a person can read name only tasks that person reads. The same holds for `move_to` of
    item 12. **With the feature switch off** nothing of this stops half-way: the transition checks of item 6, the
    refusal while a change is pending and the job `work.workflow_change` are integrity of data that exists, not
    features, and work whatever the switch says (section 11 item 2); the switch only keeps an admin from starting a
    new change.
14. **Moving a task to another topic** (`PUT /v1/tasks/{task}/fields` `{topic_id}`, as today; `null` takes the
    topic away) keeps the task's category and changes, in the same transaction:
    - **status:** one rule, the trigger's (item 4): a status that is valid in the target topic's workflow stays –
      so a move between two topics that share a workflow keeps the status –, and one that is not becomes NULL, the
      default status of the task's category there, unless the request names a `status_id` of the target workflow
      in the task's category. A `status_id` of another category is `400 request_invalid` (`/status_id`): changing
      the category is a transition, made by a second request in the target workflow. No transition and no
      condition is checked for the move itself, because the category stays. The resolution stays: it is the
      organization's (item 8);
    - **sprint:** `sprint_id` becomes NULL (a sprint belongs to a board of the old topic), unless the same request
      names a sprint of the target topic;
    - **rank and board:** the rank is one order per organization and stays; a board shows the tasks of its topic, so
      the task leaves the old topic's boards and stands on the target's in the column of its status;
    - **key:** section 2 item 6;
    - **type and parent:** a type the target topic does not offer is `400 request_invalid` (`/issue_type`) unless the
      request names one it offers – this is judged for the moved task alone; its sub-tasks keep their type whether
      the target offers it or not, as a task keeps a hidden type (section 2 item 2), so sub-tasks never refuse a
      move for their type; the parent stays (an epic may hold children of other topics, section 2 item
      3); a sub-task has its parent's topic, so the sub-tasks of the moved task move with it, each by the same
      rules and with its own audit row; the move is all or nothing, and one sub-task the caller may not write
      refuses it with `403 forbidden` (`detail.reason` `subtasks_not_writable`) and nothing is
      changed (the sub-tasks are in the task's workgroup, so the caller reads them and the refusal reveals
      nothing); a sub-task is never moved alone (`409 hierarchy_invalid`).
      **Giving a sub-task a parent of another topic** is such a move of that sub-task: its topic becomes the new
      parent's and this item applies to it (status, sprint, key, type).

    One audit row `task.fields` names the topic and every field the move changed. A topic itself is never removed
    (ADR-107 §3) and this design adds no archiving of a topic: its workflow assignment, keys, boards and sprints stay
    as long as the hub does.
15. **What names a status when that status goes** – by an archive with `move_to` (item 12) or by another workflow
    for the topic (item 13). Nothing that names it becomes silently empty or silently different; the hub handles
    each in the transaction of the change:
    - **Board columns** (`board_column_status`) follow the tasks, status by status. **A default status is mapped
      by its category, in every workflow:** the row of a default status holds `category` and no `status_id`
      (section 3 item 3) – as a task in a default status holds no `status_id` –, so it names "the default status
      of this category in the topic's workflow", whatever that workflow is. Such rows are untouched by a workflow
      change: the column that showed the old default of a category shows the new one, exactly where its tasks
      go. That is also the built-in case: a board configured under the built-in workflow has only category rows,
      and they keep working when the topic gets an own workflow. For every other status the hub ends the row of
      each status that goes and, with the same
      mapping as for the tasks (`move_to`, or the `mapping` of item 13), puts the target status into the column the
      old one stood in, unless the target already stands in a column of that board (a target that is a default
      status already has its category row or gets one). A status of the new workflow
      that no mapping leads to stands in no column; the hub's answers for a board name these in
      `unmapped_status_ids`, and the board and its settings show "{n} statuses are in no column – their tasks are
      not on this board" with the link to the settings. A board is therefore never empty without saying why.
    - **Automation rules** that name the status in their trigger (`from`, `to`), in a condition or in the action
      `transition` are not rewritten – a rule with another status is another rule. The hub disables each (`enabled`
      false, audit `automation.disable` with `reason: status_gone`), notifies its author (`automation.notice`), and
      the rule lists show it as "needs attention: names a status that no longer exists" until an admin edits it;
      saving a rule that names a status that is archived or not of the topic's workflow is `400 request_invalid`.
      A rule that names categories only is not affected.
    - **Query texts** in saved filters, quick filters, gadgets (sealed, so the hub cannot change them) name statuses
      by name. The resolver of section 6 does not turn the name of an archived status, or a name no status of the
      queried topics has, into an empty result: it is the error `value_archived` or `value_unknown` at its position.
      A quick filter or gadget with such an error is shown in its attention state with that sentence and is not
      applied; nothing is filtered by it.
    - **Transitions** to or from an archived status are archived with it. A category is never left without a live
      status, because its default status cannot be archived (item 2).
16. **Reading the configuration of a topic.** What the hub holds about a topic is read with one route: `GET
    /v1/orgs/{org}/topics/work` (org member) answers `{topics: [topic_work]}` for **every topic of the
    organization** – the hub knows them: a topic is the `ref` of a `topic.profile` event of the org scope, the hub
    accepts a `topic_id` only when such a `ref` exists, and a topic is never removed (ADR-107 §3; `topic_known`
    of `src/agent_hub/tasks/fields.py`); a topic without a stored configuration answers the defaults –, by
    `topic_id` descending (a UUIDv7, so the newest project first, the order of a list by the base's rule), paged
    as the other lists of 03-api.md §4.18: an opaque `cursor`
    and `limit` (default 50, at most 200), the answer names `next_cursor`, null on the last page, and `total`,
    the number of the organization's topics; with `?workflow=<id>` only the topics that use that workflow, whose
    `total` is the number "projects that use it" on the workflow's page –, and
    `GET /v1/orgs/{org}/topics/{topic}/work` one of them, with `topic_work`
    `{topic_id, workflow_id | null, change_pending, keys {started}, open_tasks}` – the workflow in use (null: the default
    workflow), whether a change of it is still being worked off, whether the topic's keys were started (section
    2; the field is added by the package of the keys), and `open_tasks`, the number of tasks of the topic in no
    `completed` status that the caller reads, counted as the counts route counts (0 when the caller reads none).
    **This list is the one source of the projects pages** (section 10): their number is its `total`, their rows
    are its rows with `open_tasks`, so a project without a task the caller reads is listed like every other. The
    last number given is not answered: it is the number of
    tasks of the topic over every workgroup (Context, rule 3, the exception of running numbers). The read of one
    task's transitions (item 6) answers, for a topic with the built-in workflow, the moves to the two other
    categories with `transition_id` and `to_status_id` null and no `blocked_by`. The project settings, the dialog
    of a move to another topic, the resolver of the query language (which statuses a topic has), the notice of a
    pending change and the agent tool (`topic work`) read it. No existing route does this: a topic
    exists at the hub only as the `ref` of its sealed events (`GET /v1/scopes/{org}/events?kinds=topic.profile`
    answers names the hub cannot read, nothing the hub holds), so the read is new (section 12).

**Zero knowledge.**

| Data | Where | Who sees it in clear |
|---|---|---|
| workflow, status, transition and resolution IDs, category, position, flags, condition codes | hub tables | the hub (IDs and codes) |
| a task's status ID, resolution ID and the time of its last status change | `hub.task` | the hub |
| names of workflows, statuses and transitions; names of resolutions | `workflow.profile`; `resolution.profile`, sealed (org key) | members |

**Contracts.** `api/workflows.*`, `api/workflow-put.*`, `api/workflow-archive.*`, `api/topic-workflow-put.*`,
`api/topics-work.*` and `api/topic-work.*` with the object `topic_work` (item 16), `api/task-transitions.*` (the read
of item 6), `api/resolutions.*`, `api/resolution-put.*`, `api/resolution-archive.*`; `api/objects.json`
(`workflow`, `workflow_status`,
`workflow_transition`, `resolution`; `task_row` gains `status_id`, `resolution_id`, `status_at`);
`api/task-fields-put.request.json` (optional `status_id`, `resolution_id`); `api/workgroup-tasks.request.json` (this section's plain filters and `order` values, as the two tables of 03-api.md §4.18 list them (the row of the task list and "The values of `order`")) with `api/workgroup-tasks.response.json` (`order_key` for `order=status`); `common.json` (`workflow_condition`);
`events/workflow.profile.json`, `events/resolution.profile.json`; `enums/error-codes.json`
(`transition_not_allowed`, `condition_failed`);
`audit/task.fields.json` (optional `status_id`, `from_status_id`, `transition_id`, `resolution_id`, `system`,
`reason`); `audit/workflow.put.json`, `audit/workflow.archive.json`, `audit/workflow.unarchive.json`,
`audit/topic.workflow.json`, `audit/resolution.put.json`, `audit/resolution.archive.json`,
`audit/resolution.unarchive.json`; `changes/WM-02.md`.

**Bounds.** 50 live workflows per organization, 30 live statuses and 200 live transitions per workflow, 20 live
resolutions per organization. **The stored objects are bounded as well** – nothing is deleted, so an archived
status, transition or resolution stays stored: a workflow holds at most 100 statuses and at most 400
transitions, live and archived together, and an organization at most 100 resolutions, live and archived
together. Beyond each bound `413 quota_exceeded` (scope `workflow`; its description of `detail.quota` in
`contracts/common.json` names each bound with its unit – workflows, statuses, transitions, resolutions). A
request that would add an object beyond a total bound is refused that way; archiving and restoring add no object
and stay possible. So the read of one workflow and the full structure of its `PUT` hold at most 100 statuses and
400 transitions, and the list of the resolutions at most 100 rows. No bound counts tasks.

**The sealed bodies stay below the event limit – one computation for every new sealed kind of this ADR.** An
event's ciphertext is at most 256 KiB, 262 144 bytes (03-api.md §12), and the hub refuses a larger one. A body is
UTF-8 JSON (04-crypto.md §4.3), and its ciphertext is 16 bytes longer, the tag of AES-GCM. The computation takes
the largest form of each part: a character as six bytes (four in UTF-8 at most; six is the escape `\u00XX` that
JSON writes for a control character), an ID as the 36
characters of a UUID, an entry of a map `{<id>: <name>}` as 42 bytes beside its name (the ID, four quotes, a colon
and a comma), and the keys and punctuation of an object as the number of bytes the row names. Lengths count
characters (code points), as in ADR-455 §2. A name or title is 1–60 characters on one line, so at most 360 bytes,
and an entry of a map at most 402.

| Kind | Bounds of the body | Largest body in bytes |
|---|---|---|
| `workflow.profile` | the name; one name per stored status and transition, at most 100 and 400 (the stored bounds above) | 500 × 402 + 360 + 60 = 201 420 |
| `resolution.profile`, `type.profile` | the name | 360 + 20 = 380 |
| `topic.work` (section 2) | a key of at most 10 characters of `A-Z0-9`, one byte each; at most 10 former keys | 11 × 13 + 30 = 173 |
| `board.profile` (section 3) | the name; one name per stored column, at most 50 (section 3, Bounds); at most 10 quick filters, each an ID, a name and a query of at most 2 000 characters | 360 + 50 × 402 + 10 × (36 + 360 + 12 000 + 60) + 60 = 145 080 |
| `sprint.profile` (section 4) | the name; a goal of at most 500 characters | 360 + 3 000 + 30 = 3 390 |
| `filter.profile` (section 6) | the name; a query of at most 4 000 characters (section 6 item 1) | 360 + 24 000 + 60 = 24 420 |
| `dashboard.profile` (section 7) | the name; at most 16 gadgets (six figures, ten panels), each a title, at most five IDs (its own, a filter, a board, a sprint, a topic), a query of at most 2 000 characters and at most 300 bytes of codes, dates, keys and punctuation | 360 + 16 × (360 + 180 + 12 000 + 300) + 80 = 205 880 |
| `automation.profile` (section 8) | the name; a description of at most 500 characters | 360 + 3 000 + 40 = 3 400 |
| `task.worklog` (section 9; workgroup scope, WM-16b) | a note of at most 500 characters | 3 000 + 20 = 3 020 |

These are the ten new event kinds of this ADR (section 12, "Added"; 04-crypto.md §4.3), each with its row. The largest of them, `dashboard.profile`, is 79 % of the limit and `workflow.profile` 77 %. The schema of each
body (`contracts/events/<kind>.json`) carries its bounds – the lengths and the numbers of entries –, the writing
client refuses a body beyond them, and a reader ignores a body that breaks its schema, as for every sealed
profile (section 7, Bounds). The stored bounds of the hub (statuses, transitions, columns) are what keeps a body
that names every stored object within its own.

**Routes and commands.** `GET /v1/orgs/{org}/workflows` and `GET /v1/orgs/{org}/workflows/{workflow}` (org member);
the routes above. The read of one workflow names `live_statuses` and `live_transitions`, the hub's numbers of its
live statuses and transitions, which its page shows – the answer holds the archived ones as well, and no client
counts a part of a list. **Archived objects in the reads – one rule for every list of this ADR:** a list answers the live
objects, and with `?archived=true` the archived ones as well, each with its `archived_at` (the workflows, the
resolutions, the own issue types, the boards of a topic, the rules; the sprints of a board by `?state=`); the
read of one workflow answers its archived statuses and transitions with `archived_at`, so that the full-list
pages can offer "Restore". **Commands of the agent tool – one list for the whole ADR:** every route of this design has its
command with its options in one table, "Routes and commands" of the section "Work management (planned)" of
`agent-parity.md`; the sections of this ADR name commands only, never an option, so the two cannot drift. For
this section: `workflow`, `resolution`, `topic workflow set`, `topic work`, `task transition`, `task
transitions`; the existing `task edit` keeps setting the status by its category (item 9) and moves a task to
another topic (item 14). Where a workflow is given as a whole, the tool writes the structure to the hub and the
names to `workflow.profile`.

**Alternatives.** *Status names as hub columns:* hub-side filters by name, but the first plaintext names at the hub.
*Seeded default rows per organization:* every organization and every old task would need rows and a data migration;
the built-in default needs none and an old hub release keeps writing valid rows. *Transitions checked by the clients:*
two implementations, and an agent or an older client could skip them. *A new task state per status:* ADR-107 already
rejected mixing the person's bookkeeping with the agent's state.

### 2. Issue types, hierarchy and keys per topic

**Context.** A task has no type and no parent. Its handle is `#<number>` per organization (`task.number`, ADR-095). A
key such as `SEC-012` exists only as a unique text field of a topic, checked by the clients (ADR-455 §2).

**Decision.**

1. **Types.** `task.issue_type` is one of `epic`, `story`, `task` (default, every existing task), `bug`, `subtask` and
   `custom`; with `custom`, `task.type_id` names a row of `issue_type` (`id`, `org_id`, `level` `epic` | `standard` |
   `subtask`, `icon` – a code of the closed icon list of section 10 –, `color`, `created_by`, `created_at`,
   `archived_at`). The five built-in types have fixed levels (`epic`: epic; `story`, `task`, `bug`: standard;
   `subtask`: subtask), fixed icons and names from the catalogs. The name of an own type is sealed in the org-scope
   kind **`type.profile`** (`ref` = the type ID, org admin) `{name}`.
2. **Types of a topic.** `topic_type` (`id`, `topic_id`, `org_id`, `issue_type`, `type_id` NULL, `position`,
   `hidden_at`) lists
   the types a topic offers; a topic without rows offers the five built-in ones. A hidden type stays on the tasks
   that hold it and is offered no more.
3. **Hierarchy.** `task.parent_id` NULL → `task`. The hub enforces: **parent and child are tasks of the same
   workgroup** (a `parent_id` in another workgroup, like one the caller cannot read or an unknown one, is `400
   request_invalid` `/parent_id`);
   the parent's level is exactly one above the child's (epic → standard → subtask); a task of level `subtask` has a
   parent (`400 request_invalid` `/parent_id` without one); an epic has none. Rights: `task:write` on the child;
   the parent is readable by whoever reads the child. A change of type that breaks the levels of the task's parent
   or children is `409 hierarchy_invalid`. A parent holds at most 500
   children (`413 quota_exceeded` with the scope `task`, which exists: `detail.quota` of `contracts/common.json` names it
   for the links of a task, ADR-455 §4, and its description gains the children; the new scopes are `workflow`,
   `board`, `sprint` and `automation`).
   **A task's workgroup never changes,** so a tree cannot leave its workgroup: the platform has no move of a task
   to another workgroup – the fields route takes `status`, `urgency`, `assignee_id` and `topic_id` and no
   workgroup (`contracts/api/task-fields-put.request.json`), no statement of `src/agent_hub` updates `task.wg_id`,
   the task page has no such control (06-web.md §5.2b), and the hub refuses an event that would put a task into a
   second workgroup (04-crypto.md §4.3). This design adds none. The trigger `task_tree_workgroup` (BEFORE INSERT
   OR UPDATE OF `parent_id`, `wg_id`) is only the guard of the invariant "parent and child share the workgroup":
   it refuses a row whose parent, or one of whose children, is in another workgroup, whoever writes it. This is the
   narrowing of the Context: an epic and its stories
   are planned in one workgroup; a topic, a board and a sprint still span workgroups. It is what lets every reader
   of a task read its parent, its epic and its children, and it is why nothing in this design needs a per-reader
   view of a tree.
   **Topics in the hierarchy:**
   - **A sub-task always has the topic of its parent.** The hub sets it when the sub-task is created or gets its
     parent (a `topic_id` in the request that differs is `400 request_invalid` `/topic_id`), a sub-task's topic is
     never set on its own (`409 hierarchy_invalid`), and it changes only with its parent's topic or with its parent:
     a sub-task that gets a parent of another topic moves to that topic by section 1 item 14. So a
     sub-task has a key of its parent's topic, stands on that topic's boards and can take its parent's sprint
     (section 4 item 2), and no rule of topics, boards and sprints meets a sub-task of another topic.
   - **An epic may hold children of other topics** (a story of topic B under an epic of topic A). Each child keeps
     its own topic, key, workflow, boards and sprints; nothing of the epic's topic applies to it. The epic's
     progress counts all its children; the swimlane "epic" of a board groups the board's cards by
     their epic, which is in the card's workgroup and so readable with the card, whatever its topic; the timeline
     of a topic lists that topic's epics with all their children, each child with its own key (section 5). An epic
     is in no sprint and on a board only as a swimlane or a badge, so its topic sets no rule for its children.
4. **Children and progress – no route of their own.** The children of a task are the existing task list of its
   workgroup with the filter `parent=<task>` (`GET /v1/workgroups/{wg}/tasks`; one request, because a tree lives
   in one workgroup), in the orders that list has – by creation with this section, by `rank` once the rank exists
   (section 3). Their progress is the `children` of the parent's `task_reader` (Context): `{total, todo,
   inProgress, completed}` with this section, and `points_total`, `points_completed` added by the package of the
   points (section 4). The full list of the children is the task overview with the filter `parent` – its one place
   (section 10 item 12).
5. **The epic of a task – one source.** `task_row` carries `epic_id`: the task's parent when that is of level
   epic, for a sub-task its parent's parent, null otherwise (an epic has none). It is the same for every reader
   of the task – the tree is in the task's workgroup – and so belongs in the row, not in `task_reader`. It is
   **derived when the row is answered**, from `parent_id` and the parent's `parent_id`; there is no column, so
   nothing can fall out of step in storage and it needs no row of the cause table and no history of its own
   (the history of `parent_id` is its history). **Kept in step in the clients:** the value of a row changes only
   when the task's own `parent_id` changes – its frame carries the new value – or, for a sub-task, when its
   story's `parent_id` changes; in that transaction the hub also sends the task frame of each sub-task of the
   story (at most 500, the bound of the children), so no client holds a row with a stale epic. A type change of
   the epic away from the level epic is refused while it has children (item 3), so it cannot change a child's
   epic. **Everything that shows or groups by a task's epic reads this one value:** the epic badge of a row or
   card, the lanes of the swimlane `epic` of the board view (section 3 item 6: the key of a lane is the
   `epic_id` of its cards), the rows of the timeline under their epic (section 5 item 2) and the group `epic` of
   the table (section 6 item 6). It comes with the hierarchy (WM-03).

   **Epic colour.** `task.color` (one of the eight colour names of the labels, ADR-455 §3; only on a task of level
   epic) colours the epic badge on its children's cards. A `color` for a task of another level is `400`; when a
   task's type changes away from the level epic, the hub sets `color` to NULL in the same request and names it in
   the audit row (the old value stays in `row_history`). The colour control stands on an epic's task page and is
   built with that page (WM-08).
6. **Keys: a sealed prefix and a hub number.** The key of a task is `<prefix>-<number>`:
   - The **number** is the hub's: `topic_key_counter` (`topic_id`, `org_id`, `last`) counts per topic, and `task_key`
     (`topic_id`, `number`, `task_id`, `org_id`, `assigned_at`, `ended_at`) holds every key ever given. A topic has
     keys from the moment an admin **starts** them (item 8): the counter row exists from then on. In a topic with
     keys the hub assigns the next number, under the row lock of the counter, when a task gets the topic (at creation
     or by a move, section 1 item 14) – by the trigger `task_key_assign` (item 9), so for every writer and whatever
     the state of the feature switch (section 11). A task moved to
     another topic gets a key there when that topic has keys; its old row gets `ended_at` and keeps resolving to the
     task for good; moved back, it gets a new number. A number is never given to another task and never reused. A
     migration assigns no key.
   - The **prefix** is text chosen by people and abbreviates the topic's name, so it is sealed: org-scope kind
     **`topic.work`** (`ref` = the topic ID, org admin) `{key, former_keys}` with `key` matching
     `^[A-Z][A-Z0-9]{1,9}$` and at most 10 former keys, which keep old keys in old texts resolving after a rename.
     The clients check that no other topic of the organization uses the key or a former key before they write (every
     member reads every `topic.work` of the organization, so the check is complete, unlike the unique text of ADR-455
     §2); two writers in the same instant can still collide, and both topics then show "key not unique".
   - A task without a topic, or of a topic without keys or without a readable prefix, shows its existing handle
     `#<number>`.
   - `task_row` carries `key {topic_id, number}`; both clients compose the text. `GET
     /v1/orgs/{org}/topics/{topic}/keys/{number}` (org member) answers `{task_id}` for a readable task – by its
     current or an ended key –, else `404`.
   - A topic is never removed (ADR-107 §3), so its counter, its keys and its prefix stay; a prefix and its former
     prefixes stay taken for the uniqueness check as long as the `topic.work` event exists, which is for good.
7. **Keys everywhere.** Both clients show the key wherever a task is named (rows, cards, the task page, links, the
   history, notifications, the title of the browser tab) and accept `KEY-123` and `#42` wherever a task is named
   (every command that names a task, the search field, the query language, the link dialog). In chat, whiteboard and
   description texts a key is turned into a link by the reader's client; the text itself is unchanged and sealed.
8. **Starting the keys of a topic, and existing key lists (`SEC-NNN`).** `POST
   /v1/orgs/{org}/topics/{topic}/keys/start` `{items?: [{task_id, number}]}` (org admin, at most 2 000 items; once
   per topic: a repetition with the same items answers the stored result, other items `409 conflict`) creates the
   counter and numbers every task the topic has, in every workgroup: first the named tasks with the numbers named
   for them (each positive and named once, each task of the topic and readable by the caller, else `400
   request_invalid` and nothing is written), then every other task of the topic by `created_at`, `id` from the
   highest named number on. This is configuration: it gives each task a number and changes no field of a task. The
   answer is `{adopted}`, the number of the caller's named items; it names no last number (the exception of running numbers).
   **A start and an insert at the same moment:** the start first takes the row lock of the organization's
   `task_counter` row – the lock every insert of a task of the organization takes (`task_rank_assign`, section 3
   item 1) and that `task_key_assign` takes before it looks for the topic's counter. So an insert or a topic move
   runs wholly before the start, and is numbered by it, or wholly after it, and is numbered by the trigger; no task
   of a started topic is left without a key. The unique text field of ADR-455 stays what it is; the command `topic key set` of the agent tool can adopt it: it
   reads the field's sealed values of the tasks the caller
   reads, parses `<prefix>-<number>`, answers what it would do in the JSON object of its dry run (the default,
   as `task import` has one) and, when told to apply, calls
   the route and then writes the prefix (`topic.work`). **A partial read:** values in workgroups the caller does not read are
   invisible to the tool, so those tasks are not among the items and get the numbers after the adopted ones; the
   dry run's object **always** carries that notice – the tool cannot count tasks it does not read, so the notice
   does not depend on whether there are any – beside what it would adopt, and a key list is
   therefore adopted by a person who reads every workgroup that uses the topic (the advice of ADR-455 §2). A value
   that does not parse, or a number two tasks hold, ends the dry run with an error of the tool that names the
   rows. (The names of these fields are WM-03's to settle, package rule 16.) Afterwards the field can
   be archived; nothing is removed. A topic whose keys were started but whose prefix is not written yet shows
   `#<number>` until it is.
9. **What follows a task's topic holds for every writer.** A statement that changes `task.topic_id` may come from
   code that knows nothing of this design – the previous hub release during a rollout or after a rollback, a later
   route. Four triggers therefore keep the state valid without the route's help. Each **only repairs what is
   invalid in the row as it would be stored**; none depends on what a statement "set", which a trigger cannot
   know. The route of section 1 item 14 writes a valid row itself, with its checks, refusals and audit rows, and
   the triggers then find nothing to do:
   - `task_status_sync` (section 1 item 4): a `status_id` that is not a non-default status of the new topic's
     workflow in the task's category becomes NULL; one that is valid there stays; the resolution is not touched
     by a topic change;
   - `task_key_assign` (AFTER INSERT OR UPDATE OF `topic_id`, acting when the topic differs): takes the row lock of
     the organization's `task_counter` row (item 8), ends the task's open key and, when the new topic has a counter
     row, gives the next number – this is how every task of a topic with
     keys gets its number, whoever inserts or moves it and whatever the feature switch says;
   - `task_subtask_topic` (AFTER UPDATE OF `topic_id`): gives the task's children of level subtask the same topic
     (their keys follow by the trigger above);
   - `task_sprint_topic` (BEFORE UPDATE OF `topic_id`, with the sprints): clears a `sprint_id` whose board belongs
     to another topic than the new one.

   A fifth trigger, `task_tree_workgroup` (item 3), changes nothing: it guards that parent and child share the
   workgroup.

   The old values stay in `row_history` by the history triggers (`topic_id` is watched for this from this section
   on). The triggers write no audit row: a writer that
   knows the design writes its own, and a statement of a previous release is audited as that release audits it
   (Context, "Every change of a task column, by its cause").
   **Request fields of this section (what gives every stored value):** an own type's `level`, `icon` and `color`
   come from the body of its `PUT`; `level` never changes after creation (`400`), because tasks hold the type;
   `topic_type` rows come from the ordered list of `PUT …/topics/{topic}/types` (`issue_type`, `type_id`, `hidden`),
   their `id` and `position` from the hub. The list is the full list, as a workflow's: a stored row that the body
   omits is `400 request_invalid`; a type is taken out of the offer with `hidden: true` and comes back with
   `hidden: false`, and no row is removed.

**Zero knowledge.**

| Data | Where | Who sees it in clear |
|---|---|---|
| type code, type ID, level, icon code, colour name, parent ID, key number, topic settings | hub tables | the hub (IDs, codes, numbers) |
| names of own types | `type.profile`, sealed (org key) | members |
| key prefix and former prefixes | `topic.work`, sealed (org key) | members |

**Contracts.** `api/task-fields-put.request.json` and `api/tasks-create.request.json` (optional `issue_type`,
`type_id`, `parent_id`, `color`; the one list of what `POST /v1/tasks` gains is section 10 item 4); `api/workgroup-tasks.request.json` (this section's plain filters and `order` values, as the two tables of 03-api.md §4.18 list them (the row of the task list and "The values of `order`")) with `api/workgroup-tasks.response.json` (`order_key` for `order=type`) and `common.json` (the `detail.reason` value `keys_not_started` of the refused `order=key`), `api/issue-types.*`, `api/issue-type-put.*`,
`api/topic-types-put.*`, `api/topic-key.*`, `api/topic-keys-start.*`; `api/objects.json` (`task_row` gains
`issue_type`, `type_id`, `parent_id`, `color`, `epic_id`, `key`; `task_reader` gains `children`; `topic_work` gains `keys`);
`common.json` (`issue_type`, `issue_level`, `work_icon`); `events/type.profile.json`, `events/topic.work.json`; `enums/error-codes.json` (`hierarchy_invalid`);
`audit/task.fields.json` and `audit/task.create.json` (the new fields), `audit/task.key.json`,
`audit/issue_type.put.json`, `audit/issue_type.archive.json`, `audit/issue_type.unarchive.json`,
`audit/topic.types.json`, `audit/topic.keys_start.json` (the admin who started the keys of a topic and the number
of adopted items – one row per start, also for a topic without tasks; the keys themselves are `task.key` rows);
`changes/WM-03.md`.

**Bounds.** 50 live own types per organization and at most 100 stored, live and archived together – an archived
type stays stored, and a request beyond either bound is refused, while archiving and restoring add no stored
type and stay possible at the stored bound – (`413 quota_exceeded` with the existing scope `org`, the scope of
a limit per organization, whose description in `contracts/common.json` gains them with their unit – "the own
issue types of an organization, in types" –, as it names the links of a task "in links"; WM-03. On the base
the scope `org` is a limit in sealed bytes – a context checkpoint or an attachment per organisation –, so with
the types it has two units, and the description names the unit with each use: `limit` and `used` of
`detail.quota` are sealed bytes for a checkpoint or an attachment and numbers of types for a refused type).
So the list of
the types a topic offers, which is read and written whole and keeps a row for every type the topic ever
offered, holds at most 105 rows: the five built-in types and the stored own types of the organization (one row
per type, the unique index `topic_type_one`). 500 children per
parent (the existing scope `task`, item 3, "the children of a task, in tasks"; WM-03); 2 000 items per start of keys (`400 request_invalid`, a bound of the request). No
scope is added here.

**Routes and commands.** `GET /v1/orgs/{org}/issue-types`, `PUT /v1/orgs/{org}/issue-types/{type}`, `POST
…/issue-types/{type}/archive|unarchive` (org admin); `GET|PUT /v1/orgs/{org}/topics/{topic}/types` (the read answers, beside the list, `offered` and
`hidden`: the hub's numbers of the types the topic offers and of those it hides, the summary of the project's
types page); the routes above.
Whether a topic's keys were started is read with the topic's configuration (`keys` of
`topic_work`, section 1 item 16). An archived own type stays on the tasks that hold it and is offered no more, as a
hidden one; archiving refuses nothing. Commands (agent-parity.md, "Routes and commands"): `type …`, `topic types`,
`topic key set`, `task capture` and `task edit` (type, parent, colour), `task children` (the task list with the filter
`parent` and the progress of the parent's `task_reader`).

**Alternatives.** *A plaintext prefix at the hub:* one request resolves a key, but the hub would hold a word people
chose for a topic whose name is sealed; the token check of ADR-046 would not catch it, and 04-crypto.md §7 lists no
such data. *A key per organization instead of per topic:* that is the existing `#<number>`. *The key as a unique
custom field:* checked by clients only, not race-free, not visible to a writer without access to every workgroup
(ADR-455 §2), and no counter. *A free hierarchy of any depth:* cycles and unbounded trees; three levels are what the
order names.

### 3. Rank, the status board, swimlanes, WIP limits and board configuration

**Context.** Lists are ordered by activity, creation or urgency. The board of ADR-108 has the agent situations as its
columns and no order a person sets.

**Decision.**

1. **Rank.** `task.rank` is a text of the characters `0-9a-z` (collation `C`, at most 40 characters), unique per
   organization, and orders every task of an organization: the backlog, a sprint, a board column and the children of
   a task are all sorted by it. The hub computes it (`agent_hub.work.rank`): a new task gets a rank after the
   organization's last; a move gets the midpoint string between its new neighbours. The migration ranks the existing
   tasks of each organization by `created_at`, `id` with evenly spaced ranks of eight characters, and from then on
   every new task gets its rank from the trigger `task_rank_assign`, whatever the state of the feature switch
   (section 11). **Two tasks created at once:** `task_rank_assign` itself makes sure the organization's
   `task_counter` row exists (`INSERT … ON CONFLICT DO NOTHING` – the first insert of an organization that names
   its number finds none) and then takes its row lock (`SELECT … FOR UPDATE`) before it reads the last rank. It
   does not rely on the existing trigger `task_number`, which creates and locks that row only when an insert names
   no number (migration `0037_main_agents`). So two inserts of one organization are ranked one after the other and never get the same
   rank; the unique constraint is the backstop.
2. **Moving.** A single task is placed by the fields route: `PUT /v1/tasks/{task}/fields` takes `rank
   {before_task_id | after_task_id}` alone or together with `status_id` or `sprint_id`, so a drop on a board or in
   the backlog is one request and one transaction. Several tasks are ordered by `POST /v1/tasks/rank` `{task_ids
   (1–100, in their new order), before_task_id | after_task_id}` (`task:write` on each moved task, `task:read` on the
   anchor, one organization; a task the caller reads but may not write is `403 forbidden`, a task or an anchor the
   caller cannot read is `404 not_found` like an unknown one, and in both cases nothing is moved), which answers
   `{ranks: [{task_id, rank}]}`. The fields route sets values of one task; this route sets nothing but the order of
   up to 100 tasks relative to an anchor, in one transaction, which the fields route cannot express (section 12).
   Audit `task.rank` on each moved task with the rank before and after. When a midpoint would exceed 40 characters
   the hub spreads the ranks of up to 200 neighbours evenly in the same transaction; a spread changes no order and
   needs no audit row – nobody acted –, while the rank each task had before is kept in `row_history` by the watched
   column (Context, "Who changed what"). The uniqueness of the rank per organization is a **deferrable** unique
   constraint (`task_rank_unique`, `DEFERRABLE INITIALLY IMMEDIATE`): it is checked at the end of every statement,
   and only a spread sets it deferred for its own transaction (`SET CONSTRAINTS task_rank_unique DEFERRED`), where
   it is checked at the commit, because a spread passes
   through states in which two tasks would share a rank; the trigger that ranks a new task is `task_rank_assign`,
   and the list of one workgroup by rank uses its own index (`wg_id`, `rank`).
3. **Boards.** `board` (`id`, `org_id`, `topic_id`, `mode` `scrum` | `kanban`, `swimlane` `none` | `assignee` |
   `epic` | `urgency`, `estimate` `points` | `time` | `count`, `completed_days`, `backlog_split`, `position`,
   `version`, `created_by`, `created_at`, `archived_at`), `board_column` (`id`, `board_id`, `org_id`, `position`, `wip_max`
   NULL, `archived_at`) and `board_column_status` (`id`, `board_id`, `org_id`, `column_id`, `status_id` NULL,
   `category` NULL, `ended_at`; both carry `org_id` – one principle for every table of this ADR: each row is
   exported with its organization by its own column –: exactly one of `status_id` and `category` is set. **A default status is always mapped by its
   `category`** – in the built-in workflow and in every own one –, any other status by its `status_id`; so the
   map of the default statuses survives every workflow change (section 1 item 15), as `status_id` NULL does on a
   task. A status belongs to at most one column
   at a time; a changed map ends the old row and adds one; a status in no column is not on the board. The API
   speaks in status IDs as everywhere: a board's map and `status_ids` name a default status by its ID where the
   workflow has rows, and the hub stores the category). Names are
   sealed in the org-scope kind **`board.profile`** (`ref` = the board ID, org admin) `{name, columns: {<column id>:
   <name>}, quick_filters: [{id, name, query, pinned?}]}` (at most 10 quick filters, each a query of section 6 of
   at most 2 000 characters; at most two are `pinned`, item 8a; the sizes: section 1, Bounds).
4. **The default board is computed.** A topic without a board row has one board all the same: `GET
   /v1/orgs/{org}/topics/{topic}/boards` answers it with `board_id` null – mode `kanban`, one column per live status
   of the topic's workflow in its order, named after the status, no limits. The answer of that list names `live` and
   `archived`, the hub's numbers of the topic's live and archived stored boards, which the project's boards page
   and its settings show. Saving its configuration creates the row
   (`PUT /v1/orgs/{org}/boards/{board}` with a client-chosen UUIDv7, org admin, `expected_version`). **A new board
   names its topic:** the body's `topic_id` is required when the board does not exist (`400 request_invalid`
   `/topic_id` without it) and never changes afterwards (another `topic_id` for a stored board is `400`; a board for
   another topic is a new board); the hub gives a new board the topic's next `position`, and the columns of the
   body carry client-chosen UUIDv7 IDs. A stored column the body omits is `400`; a column is archived by `archived:
   true` in the body, and its statuses then stand in the column the same body maps them to, or in none – the
   answer names those in `unmapped_status_ids`, as after a workflow change (section 1 item 15). **Archiving a
   column is final:** a column is a position, a name and a limit, and a new column does everything a restored one
   would; `archived: false` for an archived column is `400`, no client offers it, and the archived row stays
   (E-66). This is the one archive of the design without a way back, said here on purpose. (The void of a work log
   has no way back either, section 9 item 5; it is no archive – a voided log is replaced by a new one.) `GET
   /v1/orgs/{org}/boards/{board}` answers one stored board. **The computed default board has an address too:**
   wherever a route names `{board}`, the value `default-<topic id>` names the computed default board of that topic
   while the topic has no stored board (`404` once it has one), so its view, its column pages and its backlog are
   read like any board's; saving its configuration with a real UUIDv7 creates the row.
   **Archiving a board** (`POST …/boards/{board}/archive`, org admin; `…/unarchive` takes it back, with its columns
   and status map as they were; the sprints archived with it stay archived) strands no task, because a task belongs to its
   topic and not to a board: the tasks stay on the topic's other boards, and a topic whose last stored board is
   archived has the computed default board again. A board with an active sprint is not archived (`409 conflict`,
   `detail.reason` `sprint_active` – every member sees a board's sprints, so nothing is revealed): the sprint is
   completed first. The board's `future` sprints are archived with it by the rule of section 4 item 3. The route with archive and
   unarchive comes with the boards (WM-05); the refusal while a sprint is active and the archiving of the future
   sprints come with the sprints (WM-07), which the web dialog needs as well (WM-19 depends on both).
5. **The board view is computed by the hub.** `GET /v1/orgs/{org}/boards/{board}/view` `?lane=<key>&where=<hub
   predicate>` (org member; over the tasks of the board's topic in the workgroups the caller reads) answers
   `{columns: [{column_id, status_ids, count, wip_max, over_limit, cards}], lanes: [{key, count}], lanes_total,
   summary: {by_category}, transitions}`: `cards` are the first ten rows of the column by rank, `lanes` the first
   ten lanes in the order of item 6 and `lanes_total` the number of all lanes (both absent on a board without
   swimlanes), `transitions` the live
   transitions of the workflow (which columns a card may be dropped on), `over_limit` the hub's comparison of `count`
   with `wip_max` – `count`, like every figure of the view, is over the tasks the caller reads, so a limit is
   judged for each reader by what that reader sees and a column never tells of cards the reader cannot read. The sprint choice `?sprint=active|<id>|none` and the summary's `sprint` – the object `sprint_health` `{sprint_id, unit, days_left, days_total, total,
   completed, in_progress, todo}` of the chosen sprint, in the unit the board counts by: its points, the remaining
   time in seconds or the number of
   tasks (section 4 item 4; this summary is the one place of sprint health, section 7 item 2); on a board without a
   sprint the summary carries `estimate {unit, total, completed}` instead – are added to this answer by the package that builds sprints and points (section 4,
   WM-07); until then the view has neither. This is a new route beside the task list of a workgroup (`GET /v1/workgroups/{wg}/tasks`):
   that route pages the tasks of one workgroup in one order; the view answers, for one topic across the readable
   workgroups, the columns with their counts, limits and first ten cards, which a client could only build by reading
   every page of every workgroup and computing the figures itself (E-58). `GET
   …/boards/{board}/columns/{column}/cards` `?lane=&where=&cursor=` pages a column by rank, and `GET
   …/boards/{board}/lanes` `?where=&cursor=` pages the lanes of the board with their counts (item 6). A `completed` column shows the tasks completed in the last `completed_days` days (default
   14) in kanban mode and the sprint's tasks in scrum mode.
6. **Swimlanes** group the cards of every column by assignee, by epic (the parent of level epic, or the parent's
   parent), by urgency or not at all; a lane is `{key, count}` (IDs and codes; the client shows names).
   Cards without a value form the lane "No assignee" / "No epic", shown last. **The lanes are bounded and
   ordered by the hub:** a board has one lane per assignee or epic of its cards, so their number has no bound of
   its own. The board view answers the first ten (`lanes`) and their number (`lanes_total`); the full list is `GET
   /v1/orgs/{org}/boards/{board}/lanes` `?where=&cursor=&limit=` (org member; with WM-07 also `?sprint=`, as the
   view) → `{lanes: [{key, count}], next_cursor, total}`, paged in the one form of 03-api.md §4.18. One order for
   both: by `count` descending, then by `key`, the lane without a value last. (Paging in an order by a count – here
   and for the groups of the counts route, section 6 item 4 – can skip or repeat an entry whose count changes
   between two pages, as the base's list by latest activity can; the next read shows it right.) The view cannot carry the full
   list, which is why the lanes have a list route of their own (section 12). The epic of a card is its row's `epic_id`
   (section 2 item 5, the one source of a task's epic), found through the card's own parents, which are in the
   card's workgroup (section 2 item 3); the key of a lane is that ID: every lane a reader sees is an
   epic that reader reads, and there is no lane of an unreadable epic.
7. **WIP limits warn, they do not refuse.** A column over its `wip_max` is marked (`over_limit`), as on a Jira board;
   the transition still applies. Refusing belongs to a workflow condition, not to one board of several.
8. **Drag and drop.** Dropping a card on another column is one request: `PUT /v1/tasks/{task}/fields` with the
   target `status_id` and `rank {before_task_id | after_task_id}`, applied in one transaction. While a card is
   dragged the columns no live transition leads to are dimmed and take no drop; a column of several statuses shows
   one drop zone per reachable status. A refused drop (`condition_failed`) returns the card and says which condition
   failed, with the control that fixes it (assign, set the resolution). Reordering inside a column is the same
   route with `rank` alone.
   Keyboard: a focused card is picked up with Space, moved with the arrow keys, dropped with Space and released with
   Escape, each step announced in a live region; every card also has the menu "Move to …", so no function needs a
   pointer, a hover or a drag (06-web.md §12.1, §12.3).

   **Item 8a, filters of the board** (criterion C5: at most three visible filter controls, the search included). Visible
   are the search, the sprint choice on a board of mode `scrum`, and the `pinned` quick filters of the board's
   configuration as toggles – one on a scrum board, up to two on a kanban board, so never more than three controls. The profile
   may mark two filters as pinned whatever the mode; C5 wins: on a scrum board the first pinned filter in the
   profile's order is shown as a toggle and the second stands behind "More filters" like an unpinned one.
   Every other quick filter and the filters by assignee, type, epic and label stand behind the one control "More
   filters", which shows the number of active hidden filters; every active filter is a removable chip, and "Reset"
   is offered while any is active. The swimlane choice and the board choice are view options in the action group,
   not filters. The state stands in the address (`?sprint=`, `?qf=<filter id>`, one parameter per filter).
9. **The situation board stays.** The board of ADR-108 remains the third mode of the task overview's view switch with its
   code `board` in saved views; only its label changes to "Situations" / "Situationen", so that "Board" names one
   thing (criterion C10). The label changes with the package that builds the status board of a project (WM-20) –
   only then does "Board" name a second thing –, as the note in ADR-108 says.

**Zero knowledge.**

| Data | Where | Who sees it in clear |
|---|---|---|
| rank, board and column IDs, mode, swimlane and estimate codes, limits, the status-to-column map | hub tables | the hub |
| board and column names, quick filters (names and query texts) | `board.profile`, sealed (org key) | members |

**Contracts.** `api/task-rank.*`, `api/boards.*`, `api/board-put.*`, `api/board-archive.*`, `api/board-view.*`,
`api/board-column-cards.*`, `api/board-lanes.*`; `api/objects.json` (`board` with `unmapped_status_ids`, `board_column`; a card is a
`task_row`, the per-reader figures of the cards come as `readers`; `task_row` gains `rank`);
`api/workgroup-tasks.request.json` (this section's plain filters and `order` values, as the two tables of 03-api.md §4.18 list them (the row of the task list and "The values of `order`")); `api/task-fields-put.request.json` gains the write-only
`rank`; `events/board.profile.json`; `audit/task.rank.json`, `audit/board.put.json`, `audit/board.archive.json`, `audit/board.unarchive.json`;
`vectors/rank/midpoints.json` (midpoints, ends, the spread; in a sub-directory, section 11 "Contracts"); `changes/WM-05.md`.

**Bounds.** 10 live boards per topic (the project's settings list them on one page, section 10 item 11), 10 live columns per board (a board is read side by side; ten columns are
also what its settings page lists without a sub-page, section 10 item 11), 100 tasks per rank request, 10 quick
filters. **The stored columns are bounded as well:** an archived column stays stored and is final (item 4), and
every board `PUT` carries all stored columns, so a board holds at most 50 columns, live and archived together. A
`PUT` that would add a column beyond a bound is `413 quota_exceeded` (scope `board`; its description of
`detail.quota` in `contracts/common.json` names each bound with its unit – boards, columns); archiving a column
adds none. So the read of one board, the full configuration of its `PUT` and the `columns` of `board.profile`
hold at most 50 columns.

**Commands** (agent-parity.md, "Routes and commands"): `board list|create|show|edit|archive|unarchive|view`, `task
rank`. `board view` also reads one column in full and the paged list of the swimlanes (the lanes route), the web
sub-pages `…/board/:column` and `…/board/lanes`.

**Alternatives.** *A numeric position per column:* every move renumbers a column and two movers collide; a rank
string changes one row. *A rank per board:* the backlog, the sprint and the board would disagree about the order. *A
rank computed by the client:* forbidden by E-58 and two clients would have to agree byte for byte. *WIP limits that
refuse:* a second, hidden workflow rule per board.

### 4. Sprints, the backlog and story points

**Decision.**

1. **Sprints.** `sprint` (`id`, `org_id`, `board_id`, `number`, `state` `future` | `active` | `closed`, `start_date`
   NULL, `end_date` NULL, `started_at`, `started_by`, `completed_at`, `completed_by`, `position`, `created_by`,
   `created_at`, `archived_at`); `number` counts per board and gives the default name "Sprint 7". Name and goal are
   sealed in the org-scope kind **`sprint.profile`** (`ref` = the sprint ID, org member) `{name, goal}` (name 1–60
   characters on one line, goal at most 500). A board has at most one active sprint; only a board of mode `scrum`
   has sprints, and the hub keeps that both ways: creating a sprint on a board of mode `kanban` is `409 conflict`
   (`detail.reason` `board_not_scrum`), and a board `PUT` that changes `mode` from `scrum` to `kanban` while the
   board has an active or a future sprint is `409 conflict` (`detail.reason` `sprints_exist`) – the sprints are
   completed or archived first; closed and archived sprints stay with the board and do not block. Both refusals
   come with the sprints (WM-07); they write nothing, so there is nothing to audit. `GET /v1/orgs/{org}/boards/{board}/sprints` lists the sprints of a board and `GET
   /v1/orgs/{org}/sprints/{sprint}` answers one; `PUT /v1/orgs/{org}/sprints/{sprint}` (org member) creates or
   edits one – a new sprint names its board in `board_id` (required when the sprint does not exist, and never
   changed afterwards: another `board_id` for a stored sprint is `400 request_invalid`), and the hub gives it the
   board's next `number`.
2. **A task is in at most one sprint**: `task.sprint_id` NULL → `sprint`, set with `PUT /v1/tasks/{task}/fields`
   `{sprint_id, rank?}` (`task:write`); several tasks are planned by one such request each, and there is no second
   route that writes the field. Only a `future` or `active` sprint of a board of the task's topic takes tasks.
   **The sprint of a sub-task – one rule.** A sub-task is never planned on its own; the hub sets its `sprint_id`,
   and always to the same value, the **followed sprint**: the sprint of its parent while that sprint is `future`
   or `active`, and none (NULL) otherwise – when the parent has no sprint, or holds the ID of a closed or an
   archived sprint (a completed parent in a closed sprint; an open one the caller of a completion could not
   write, item 3). So the rule can never put a task into a sprint that takes none. The hub applies it at three
   moments: when the parent's `sprint_id` changes (by a person, a rule, a completion or an archive – as far as
   the caller may write the sub-tasks; one the caller may not write keeps its value, and the answer's `left`
   counts those of them the caller reads; audit `reason: parent_sprint`), when a sub-task is created, and when it
   gets another parent (the audit row of the request names `sprint_id`). **What a closed sprint holds stays:** a sub-task in a `completed`
   status whose `sprint_id` names a closed sprint keeps it at all three moments – it was completed in that sprint
   and is part of what the sprint was (item 3: "the completed tasks stay in the closed sprint for good") –, and
   no task ever enters a closed or an archived sprint. (An open sub-task that still holds the ID of a closed or
   archived sprint is not part of it – it counts as backlog, item 3 – and follows the rule like any other.) A
   `sprint_id` in a request for a sub-task is `400 request_invalid` (`/sprint_id`) unless it is the value the
   sub-task has or the value the rule gives it. **Several tasks at once:** in a bulk edit the hub's `400` is that
   task's result ("A sub-task follows its parent's sprint") and the other tasks are changed; a rule's `set_field`
   of the sprint does not apply to a task of level sub-task – the action is recorded in the run as `skipped` with
   the code `subtask_sprint`, the run's other actions apply and the run is `done`, not `failed` (so it does not
   count towards the 20 failures of section 8 item 8). An epic is in no sprint: a `sprint_id` for an epic is `400
   request_invalid` (`/sprint_id`) with its own sentence in the web client, "An epic is in no sprint" – not the
   sub-task's; the agent tool reports both as the hub's refusal with the refused field's pointer lifted
   (agent-parity.md, "Refusals a command opens") –, and the same action of a rule on an epic is `skipped` with `epic_sprint`. A task moved to another topic leaves its sprint (section 1 item 14); the trigger `task_sprint_topic` keeps that for every writer (section 2 item 9).
3. **Start and complete.** `POST …/sprints/{sprint}/start` `{start_date, end_date}` (org member; `409 conflict` while
   the board has an active sprint, `400` for an `end_date` before `start_date`) changes no task. A sprint may be
   started empty: refusing an empty one would tell a caller who sees no task in it whether it holds tasks that
   caller cannot read.
   `POST …/sprints/{sprint}/complete` `{move_open_to: "backlog" | <sprint id>}` (org member) closes the sprint and
   moves its tasks that are not in a `completed` status to the backlog (`sprint_id` NULL) or to the named `future`
   sprint, in the same transaction – **those the caller may write**. An open task the caller may not write is not
   changed: it keeps the ID of the now closed sprint and counts as backlog (item 5) until a person who may write it
   plans it again; the answer's `left` is the number of such tasks the caller reads, and one the caller cannot read
   is counted nowhere (Context, rule 2 and 3); the completed tasks stay in the closed sprint for good. Sub-tasks are moved by the rule of item 2 and by nothing else: an open sub-task follows its parent
   where the parent moves (`reason: parent_sprint`), and an open sub-task whose parent stays in the closed sprint
   (a completed parent) gets none (`sprint_id` NULL, `reason: sprint_complete`), since the sprint it would follow
   takes no tasks any more; a completed sub-task stays. **The bound of the target sprint:** the tasks move by rank while the named sprint
   holds fewer than its 1 000 tasks; those that no longer fit go to the backlog instead (which tasks fit is decided by the bound over all tasks of the
   target sprint, readable or not – the recorded exception of a bound; the numbers of the answer count only the
   moved tasks the caller reads), and the answer counts them
   apart: `{sprint, moved, to_backlog, left}` (with `move_open_to: "backlog"`, `moved` is 0 and `to_backlog` the
   number moved). Each moved task gets its own audit row (Context, "Who changed what"). All three numbers count only
   tasks the caller reads. **Archiving** (`POST …/archive`, org member) is for a `future` sprint that was never
   started; an active sprint is completed, a closed one never changes (both `409 conflict`). Archiving strands no task and refuses
   nothing: the tasks of the sprint that the caller may write go to the backlog (`sprint_id` NULL, audit `task.fields`
   with `reason: sprint_archived`), and one the caller may not write keeps the ID of the archived sprint and counts
   as backlog exactly like an open task of a closed sprint; the answer is `{sprint, to_backlog, left}`. `POST
   …/unarchive` (org member) takes the archive back while the sprint's board is live and holds fewer than 50 future
   sprints: the sprint is a `future` sprint again, with the tasks that kept its ID and without those that went to
   the backlog; it changes no task.
   **Request fields of a sprint:** `board_id` (creation only), `start_date`, `end_date` and `position` come from the
   body of the `PUT` (a new sprint without a position stands last); `number`, `state`, the `started_*` and
   `completed_*` columns and `created_by` are the hub's, set by creation, start and completion.
4. **Story points.** `task.points` is a number from 0 to 9999.5 in steps of 0.5, NULL without an estimate, set with
   the fields route. **What a board counts is its `estimate`,** and every figure of the board view, the backlog,
   the sprint health and the reports of a board is answered in that unit, named in the answer (`unit` `points` |
   `time` | `count`): the points, the remaining time estimate of section 9 in seconds (the rule of section 7 item
   1), or the number of tasks. A figure is never points under another name.
5. **The backlog** of a board is computed by the hub: `GET /v1/orgs/{org}/boards/{board}/backlog` answers `{unit,
   sprints: [{sprint, count, estimate, completed_estimate, cards}], sprints_planned, backlog: {count, estimate, cards}}`
   (`sprints_planned`: the number of the board's future sprints, the figure of the page's summary) – the active and the future
   sprints in their order and, as the backlog, the tasks of the topic that are in no `completed` status and in no
   sprint or in a closed or archived one, without epics and sub-tasks, each list with its first ten rows by rank, over the
   workgroups the caller reads; `GET …/backlog/tasks?sprint=<id>|none&cursor=` pages one list. Dragging a row between
   the lists sets `sprint_id` and the rank in one request of the fields route (`sprint_id: null` for the backlog).
   The same package adds the sprint choice and the sprint and estimate figures to the board view (section 3 item
   5); the unit `time` reads the estimate columns of section 9, so that package comes after the one of the time.
6. **Kanban mode** has no sprints. With `backlog_split` the tasks in the default status of the category `todo`
   (`status_id` NULL with `status` `todo` – where every captured task stands, section 1 item 2; a task created
   with its agent starts in progress and is on the board at once, never in this backlog) are the board's
   backlog (the Backlog page lists them, and the board view leaves those cards out: the column that holds that
   status shows its other statuses, and a column that holds only that status is not answered); without it the
   Backlog page is not offered.
7. **What a sprint was** is read from the audit rows (`task.fields` with `sprint_id`, `points`, `status_id`;
   `sprint.start`, `sprint.complete`) through the projection of section 7; no second log is written.

**Zero knowledge.**

| Data | Where | Who sees it in clear |
|---|---|---|
| sprint ID, board, number, state, dates, who started and completed it; a task's sprint ID and points | hub tables | the hub |
| sprint name and goal | `sprint.profile`, sealed (org key) | members |

**Contracts.** `api/sprints.*`, `api/sprint.*` (one sprint), `api/sprint-put.*`, `api/sprint-start.*`,
`api/sprint-complete.*`,
`api/sprint-archive.*`, `api/sprint-health.*` with the object `sprint_health`, `api/board-backlog.*`,
`api/board-backlog-tasks.*`; `api/board-view.*` (`sprint`, the sprint and estimate summary); `task_row` and the fields request gain `sprint_id`, `points`; `api/workgroup-tasks.request.json` (this section's plain filters and `order` values, as the two tables of 03-api.md §4.18 list them (the row of the task list and "The values of `order`")); `task_reader.children`
gains `points_total`, `points_completed`;
`events/sprint.profile.json`; `audit/sprint.create.json`, `audit/sprint.edit.json`,
`audit/sprint.start.json`, `audit/sprint.complete.json`, `audit/sprint.archive.json`,
`audit/sprint.unarchive.json`; `changes/WM-07.md`.

**Bounds.** 50 `future` sprints per board; a sprint holds at most 1 000 tasks; `end_date` at most 90 days after
`start_date`.

**Commands** (agent-parity.md, "Routes and commands"): `sprint list|create|show|edit|start|complete|health|archive|
unarchive`, `sprint add|remove` (one request of the fields route per task), `backlog show` (also one list in
full, the web sub-page `…/backlog/all`), `task edit` (points, sprint).

**Alternatives.** *Sprints as labels or a custom field:* sealed, so the hub could neither keep one active sprint nor
compute a burndown. *Points sealed:* every figure of a sprint would be computed in the clients against E-58.
*Several sprints per task:* Jira's history of past sprints is here the audit history; one current sprint keeps the
board and the reports unambiguous.

### 5. Start date, due date and the timeline

**Decision.**

1. **Two standard fields.** `task.start_date` and `task.due_date` (dates, NULL; `start_date` ≤ `due_date` when both
   are set), set with the fields route and at creation, shown in the detail column, as table columns and filters, and
   in the history. A date is a calendar day without a time zone. **"Overdue" is a state the hub answers:**
   `task_reader.overdue` (a boolean; Context, "Per-reader figures") is true for a task that is in no `completed`
   status and whose `due_date` lies before the current day of the reader. The reader's day is the day of the time
   zone the client names, as on the report routes (section 7 item 2): every route that answers `reader` or
   `readers` takes `tz` (an IANA name; an unknown one is `400 request_invalid` at `/tz`), and without `tz` the day
   is the UTC day, the day the job `work.due` counts by. The state stands in the reader object and not in the row
   because it depends on the caller's time zone. A client shows the mark from this field and compares no date
   with its clock; no count, order or filter depends on it (the hub's filters `due_before` and `due_after` take
   dates the client names). It comes with the dates (WM-09).
2. **The timeline is computed by the hub.** `GET /v1/orgs/{org}/topics/{topic}/timeline` `?from=&to=&parent=<task>
   &tz=&cursor=` (org member) answers the epics of the topic by rank – with `parent` the children of one epic, whose rows carry that epic as
   their `epic_id` (section 2 item 5, the one source of a task's epic) – each with
   its dates, its `span {start, due}` (its own dates, else the earliest start and the latest due date of its
   children), with `readers` beside the rows – the progress of an epic's children is `readers[].children`, the one
   source of it, not a second field of the row –, `links`: the `blocks` links between the answered rows with `late` true
   where the blocking task is due after the blocked one starts, and `summary {epics_open, due_in_window,
   late_links}` – the three figures the timeline page opens with, counted by the hub over the epics of the topic and
   their children, over the epics the caller reads (an epic's children are in its workgroup and read with it).
   The children of an epic are listed whatever their topic (section 2 item 3).
3. **Editing on the timeline** writes the two fields: dragging a bar moves both dates, dragging an end changes one;
   the keyboard moves a focused bar by a day (arrow keys) or a week (with Shift) and changes its end with Alt. A
   refused value returns the bar. A row without dates shows "Set dates" and is placed by a click or the keyboard.
4. **Zoom** week, month and quarter change the scale of the same window; the window never scrolls sideways
   (criterion C12): "Earlier" and "Later" page it, and "Today" returns.

**Zero knowledge.** `start_date`, `due_date` at `hub.task`: dates, seen by the hub like every time of a task.

**Contracts.** `api/task-fields-put.request.json`, `api/tasks-create.request.json` (section 10 item 4), `task_row` (`start_date`,
`due_date`); `task_reader` (`overdue`) and the parameter `tz` in the request contract of every route that answers
`reader` or `readers`; `api/workgroup-tasks.request.json` (this section's plain filters and `order` values, as the two tables of 03-api.md §4.18 list them (the row of the task list and "The values of `order`")); `api/topic-timeline.*`;
`audit/task.fields.json`; `changes/WM-09.md`.

**Bounds.** A window of at most 731 days; pages of `LIST_MAX` rows; at most 1 000 links per answer.

**Commands** (agent-parity.md, "Routes and commands"): `task edit` (the two dates; an empty value clears one), `timeline
show` (also every epic, the web sub-page `…/timeline/all`). A `parent` the caller cannot read is `404`
like an unknown one. A command of a route that answers `reader` or `readers` names the time zone of `overdue`
(agent-parity.md, "The reader's day").

**Alternatives.** *Dates as a custom field of type date (ADR-455):* sealed, so no hub order, no timeline and no
"due" trigger. *Dependencies of their own:* the `blocks` link is the dependency already.

### 6. The query language

**Context.** The task overview filters by fixed controls. The order asks for a language like JQL beside them, usable
in "the dashboard" (the order's word for that page), in saved views, by the API and by the agent tool.

**Decision.**

1. **One grammar, one set of vectors, two parsers.** The grammar is `contracts/query/grammar.ebnf` (below), the
   fields and functions are the files of `contracts/query/fields/` (one per area: the package that adds a column
   adds its file), and the files of `contracts/vectors/query/` hold the shared cases: text → syntax tree, tree and
   names → hub predicate and client rest, every error with its code and position, and the completions at a cursor.
   A parser knows exactly the fields the files name, so a field exists in both clients and at the hub from the
   package that adds its file, and a query that names a field no file has is `field_unknown`. The web client
   (`web/src/core/query/`, TypeScript) and the agent tool (`src/agent_platform/query/`, Python) each implement
   parser, resolver, splitter and completion and are tested against the same files, as the crypto vectors are.
   **A field file describes its fields completely and generically:** name and aliases, hub or client side, the
   operators, whether its value is a task (`task: true`, section 8 item 3), and the **value kind** from the closed list `contracts/query/kinds.json`, which the query core defines
   once with the way each kind is resolved – `code` (a closed list in the file), `number`, `date`, `duration`,
   `user` (the member directory), `task` (a key or number), `workgroup`, and `named` with the event kind and the
   path of the name in its body (`workflow.profile` statuses, `type.profile`, `sprint.profile`, `topic.work`,
   labels). Both parsers implement every kind of that list from the start, so a field a later package adds with a
   file needs no change of a parser; a field that would need a new kind changes `kinds.json` and both parsers in
   the package that adds it, and no later package of this design does.

   ```ebnf
   query      = [ or_expr ] [ order_by ] ;
   or_expr    = and_expr { "OR" and_expr } ;
   and_expr   = not_expr { "AND" not_expr } ;
   not_expr   = [ "NOT" ] primary ;
   primary    = "(" or_expr ")" | clause ;
   clause     = field compare value
              | field [ "NOT" ] "IN" "(" value { "," value } ")"
              | field "IS" [ "NOT" ] "EMPTY"
              | field ( "~" | "!~" ) string ;
   compare    = "=" | "!=" | "<" | "<=" | ">" | ">=" ;
   order_by   = "ORDER" "BY" field [ "ASC" | "DESC" ] { "," field [ "ASC" | "DESC" ] } ;
   field      = identifier | "cf" "[" string "]" ;
   value      = string | number | date | duration | key | function ;
   function   = identifier "(" [ value { "," value } ] ")" ;
   identifier = letter { letter | digit | "_" } ;
   key        = upper { upper | digit } "-" digit { digit } | "#" digit { digit } ;
   string     = '"' { char | '\"' | '\\' } '"' | bare ;
   bare       = ( letter | digit | "_" ) { letter | digit | "_" | "." | "-" } ;
   number     = [ "-" ] digit { digit } [ "." digit { digit } ] ;
   date       = digit digit digit digit "-" digit digit "-" digit digit ;
   duration   = [ "-" | "+" ] digit { digit } ( "d" | "w" | "h" | "m" ) ;
   ```

   Keywords and field names are case-insensitive; a text with a space or a reserved character is quoted; white space
   separates tokens. A query is at most 4 000 characters, 50 clauses, 10 levels deep, 100 values in a list.
2. **Fields.** Evaluated by the **hub** (IDs, codes, numbers, times): `project` (topic), `key`, `type`, `status`,
   `statusCategory`, `priority` (urgency), `assignee`, `reporter` (the task's owner), `sprint`, `parent`, `epic`,
   `resolution`, `points`, `created`, `updated` (last activity: the column `last_activity_at`, so by its one rule of the Context a sprint, rank or work-log change does not move it), `resolved` (closed), `statusChanged`, `start`, `due`,
   `originalEstimate`, `remainingEstimate`, `timeSpent`, `watcher`, `workgroup`, `agent` (the situation of ADR-108),
   `rank` (order only). **The values of `status`:** the name or the ID of a status and, besides, the three
   category codes `todo`, `inProgress` and `completed`, each meaning *the default status of that category* – the
   tasks whose `status_id` is null and whose category is that code, in any workflow, the built-in one included.
   A code is a closed value of the field (its field file, WM-02, lists the three beside the kind `named`) and
   wins over a status that bears the same word as its name, which a query names by its ID; `status IS EMPTY`
   is the parser's `op_invalid`, because every task has a status. These are exactly the keys the hub answers
   for `group_by=status` (the table "The groups of `group_by`" of 03-api.md §4.18). Evaluated by the **client** over opened sealed values: `text` (title and description), `title`,
   `description`, `label`, `repo`, `githubOrg` and every custom field `cf["<name>"]`.
3. **Functions.** Resolved by the hub: `currentUser()`, `openSprints()`, `futureSprints()`, `closedSprints()`,
   `childrenOf(key)`, `linkedTasks(key [, kind])`, `watchedByMe()`. Resolved by the client into dates before the
   request, in the reader's time zone: `now()`, `startOfDay()`, `endOfDay()`, `startOfWeek()`, `endOfWeek()`,
   `startOfMonth()`, `endOfMonth()`, each with an optional offset (`startOfWeek(-1w)`), and a bare duration (`due <=
   3d`, `created >= -7d`). So a shared view with `assignee = currentUser()` selects by each reader.
4. **Names never reach the hub.** A value that is a name (a status, type, sprint, topic key, person, label, workgroup)
   is resolved by the client to its ID through the sealed profiles and the member directory; a name that matches
   nothing or several things is the error `value_unknown` or `value_ambiguous` at its position. **Several
   organizations.** Where a request covers several organizations – the counts of `GET /v1/me/tasks/counts`, and
   by the same rule the task lists of the overview across organizations – a name is resolved separately in each
   covered organization, to that organization's IDs, and the leaf that is sent carries the IDs of all of them as
   one `IN` list, within the bound of 100 values in a list (item 1; beyond it the parser's `too_long`). A name
   is `value_ambiguous` only when it is ambiguous within one organization; a name unknown in one organization
   matches nothing there; it is `value_unknown` only when it is unknown in every covered organization. The request carries
   the **resolved tree**, not the text, and it goes to **the routes that list and count tasks today** – no new
   route:
   - `GET /v1/workgroups/{wg}/tasks` (the filtered, paged list of a workgroup, ADR-107 §5) gains the filter `where`,
     combinable with its existing filters, orders and cursor. The clients list several workgroups as the task overview
     does today (one request per readable workgroup, merged by the order: the merge the task overview and the
     agent tool already have, ADR-108 – it compares a field of the rows and then the task ID, `comesAfter` of
     `web/src/core/tasks/filters.ts` and `sort_key` of `src/agent_platform/tickets.py`; the table "The values of
     `order`" of 03-api.md §4.18 names that field for every order, and for `order=status` and `order=type`,
     whose order no field of the row holds, each row of the answer carries `order_key`, the value the hub
     ordered by; every order breaks a tie by the task ID in the direction of the order and puts a task
     without the value last in both directions, at the hub and in the merge alike – the one rule in the lead
     of that table);
   - `GET /v1/orgs/{org}/tasks/counts` (`src/agent_hub/tasks/routes.py:368`, contract `orgs-tasks-counts.*`) gains
     `where` and `group_by` (one of `status`, `statusCategory`, `type`, `priority`, `assignee`, `sprint`, `project`,
     `parent`, `epic`); with `group_by` the answer gains `groups: [{key, count}]` beside `by_status`, `by_urgency` and
     `total`, all over the same rows. **The groups are a paged list:** the base's answer of this route holds only
     counters of closed code lists (`by_status`, `by_urgency`, the situations) and so needs no paging, but a group
     per parent, assignee, sprint or project has no bound. With `group_by` the route therefore takes `cursor` and
     `limit` in the one paging form of 03-api.md §4.18 and answers one page of `groups` – ordered by `count`
     descending, then by `key` – with `next_cursor`, `groups_total` (the number of all groups) and `groups_rest`
     (the number of counted tasks in the groups after this page; 0 on the last page); the `key` of a group and
     the `where` leaf that selects exactly that group are stated together, per group, in the table "The groups of `group_by`" of 03-api.md §4.18; `by_status`, `by_urgency`
     and `total` are over all rows on every page. A group is a property of a query field in its field file: the query core
     brings the groups of the columns a task has today (`statusCategory`, `priority`, `assignee`, `project`), and
     the package of a later column registers its group with its field (`status`, `type`, `parent`, `epic` – the group by the row's `epic_id` –, `sprint`); a
     group that is not registered is `400 request_invalid` (`/group_by`);
   - `GET /v1/me/tasks/counts` (`task_counts_across`, `src/agent_hub/tasks/routes.py:443`, contract
     `me-tasks-counts.*`, read action `read.me.tasks.counts`) – the base's counters over every organization of
     the caller but those of `exclude_org`, or over the workgroups of `wg` – gains `where` and `group_by` exactly
     as the organization's route: the same registered groups, the same answer fields `groups`, `groups_total` and
     `groups_rest`, the same paging, order and statement timeout. It counts only tasks of workgroups the caller
     reads, as today, and without `where` and `group_by` its request and its answer are unchanged, so an older
     client sees no change. The task overview counts through it when it shows several organizations or several
     chosen workgroups (`web/src/core/tasks/counts.ts`), so the grouped table's counts have a hub source for
     every choice (item 6);
   - the device route of the session tool, `GET /v1/device/workgroups/{wg}/tasks`, gains **nothing** (item 6a).

   `where` is the base64url of the canonical JSON of the tree – `{and|or|not}` nodes and leaves `{field, op, value}`
   over hub fields with IDs, codes, numbers and dates (schema `common.json#/$defs/task_where`) – at most 6 000
   characters. The bound is set so that the whole request line stays below 8 KiB (8 192 bytes: 6 000 for `where`,
   the rest for the path and the other filters), the limit this design defines for it: WM-10 sets the request-line
   limit of the hub's HTTP server to at least that value in the hub's own start code, states the same minimum for a
   proxy in front of the hub in `runbooks/hub-operation.md`, and tests that a request with a `where` of 6 000
   characters is answered and one beyond is `400 request_invalid`, never a bare `414`. It never holds a name or a
   text, so it may stand in a query string. The hub validates the tree and compiles it into the statement of the
   list or the count (`agent_hub.work.where`). **A query within its own bounds can still resolve too long:** a
   name of a few characters resolves to an ID of 36, so a valid query of 2 000 or 4 000 characters can give a
   `where` of more than 6 000. The parser then answers `too_long` and no request is sent: the query field shows
   it as its inline error, on the whole query, with the sentence that the query names too many values and must
   be shortened; a stored query that resolves too long – a quick filter, a saved filter, a gadget – is shown in
   the attention state of a query that does not resolve (06-web.md §5.7, "Attention states") and filters
   nothing, and `task search` ends with the parser's error.
5. **Splitting.** The client splits the resolved tree at the top-level `AND`: a conjunct that names only hub fields
   goes to the hub; every other conjunct (a sealed field, or an `OR`/`NOT` that mixes sealed and hub fields) is the
   **client rest**, evaluated over the opened `task.meta` and `task.fields` of the rows the hub answers, with the
   bounded scan of ADR-086 and its count ("searched n tasks", "search further"). A query without a client rest is
   exact and counted by the hub; one with a rest shows the count of searched tasks. **This is the base's bounded
   search, reused as it is:** the task overview filters opened titles in the client and says "Searched the N
   most recent tasks." with "Search further" (06-web.md §5.1a, "Bounded search"; ADR-086), because titles are
   sealed. The owner rule of 2026-12-10 (Context) lets a client compute no count of its own; neither that rule,
   the documents it names nor its pull request (#898) record the base's search as an allowed case or as one to
   remove, and the rule asks that a case only a change of what is stored sealed could fix is named for the owner
   – so the client rest and every other number a client forms over sealed values in this design are the open
   decision D-906-11, and until it is decided they stay as the base has them. **`ORDER BY` a hub field is the hub's
   order.** The task list's existing parameter `order` is the one hub sort of tasks. It has nine values on the
   base (`created`, `activity`, `urgency` and the six consumption figures of ADR-477; contract
   `workgroup-tasks.request.json`, `src/agent_hub/tasks/read.py`) and gains new ones with the parameter
   `direction`. **The one list of its values** – each with its owner, its default direction, what it orders by,
   its index and the `ORDER BY` field and table column that map to it – **is the table "The values of `order`" of 03-api.md §4.18**; no other document repeats
   it. `ASC` and `DESC` are `direction`, which is defined for every value, old and new: without it every value
   keeps the direction it has, so a client from before sees no change, and the cursor keeps its names `before`
   and `next_before` (the same table). An `ORDER BY` whose first field has a value in that table is a request
   with it; one whose first field is a sealed field (`title`, `label`, `repo`, `githubOrg`, `cf["<name>"]`) sorts
   the scanned rows in the client and offers "load all", as the table does (ADR-455 §5) – a sealed-only case of
   D-906-11 –; any other field in `ORDER BY` is the parser's `op_invalid` at its position. Every sort of tasks by
   a hub value – the query, a table column, a full list of tasks – is this parameter; no client sorts loaded
   rows by a hub value.

   **The table's column sorts** (the columns of `web/src/core/tasks/table.ts`, `BUILTIN_COLUMNS`, which the base
   sorts over the loaded rows by `sortKey` of `web/src/ui/screens/tasks/TableView.tsx`, and those WM-25 adds).
   Every sortable column is one of three things:
   - *a hub order of the list* – the columns the table "The values of `order`" of 03-api.md §4.18 names: number, urgency, created, activity, status and the
     status name, type, points, start, due, estimate and remaining, and the key while the table is filtered to
     one project whose keys are started (`order=key`: the number of the open key, which the hub holds in
     `task_key` and answers as `task_row.key`; the web knows that the keys are started from `keys.started` of
     the topic's configuration, and under started keys every task of the topic has an open key, section 2, so
     the order leaves no task out);
   - *a sealed value or name, sorted in the client over the scanned rows (D-906-11, case 2):* by their sealed
     values the columns `title`, `github_org`, `github_repo`, `labels` and every custom field; by their sealed
     names the columns `assignee` (the person's name), `topic` (`topic.profile`), `workgroup` (its name), parent
     (the parent's title) and sprint (`sprint.profile`);
   - *not sortable:* the key outside one project (a key's prefix is sealed and its number counts per project)
     and in a project whose keys are not started (its tasks show `#<number>`; the hub refuses `order=key` for
     such a topic with `400 request_invalid` at `/order` and `detail.reason: keys_not_started`).
6. **Where it is used.** The task overview (`/o/:org/tasks`) gets one switch "Filters | Query" above its filter bar:
   the query field with completion (fields, operators, values of the field at the cursor, functions) and inline errors; the simple filters
   translate to a query one way ("Show as query"). A query is kept in a **saved filter**: org-scope kind
   **`filter.profile`** (`ref` = the filter ID, org member, owned by its author as a view is, ADR-455 §6) `{name,
   shared, query, deleted?}`, listed with the saved views. **`view.profile` gets no query and no new filter; it gains only values for the new
   columns and groups** (WM-25, with the table's columns): in `contracts/events/objects.json`, `view_column` gains
   `key`, `type`, `parent`, `sprint`, `points`, `start`, `due`, `estimate`, `remaining` and `workflow_status`
   (the status name), `view_group_by` gains `type`, `sprint`, `epic` and `workflow_status`, and `view_group_key`
   gains the five built-in type codes (the keys of a group by type; the other new groups have UUID keys or
   `none`, which the pattern takes today); `view_filters` and every other part of `body_view_profile` stay as
   they are – a filter over a new field is a saved filter, never a view. **What a client from before WM-25 does with a
   view that names a new value** – per client, as its code on the base behaves:
   - *The older web client* (`parseView` and `parseSort` of `web/src/core/tasks/views.ts`, `isColumn` of
     `table.ts`): it lists the view and applies it without the parts it does not know – a column it does not
     know is left out, a sort by such a column falls back to the default sort, a `group_by` it does not know
     groups nothing – so it shows the same rows in a plainer layout. It refuses to write the view
     (`view_locked` in `writeOwnView`: the stored body does not fit its contract whole, `viewBodyProblem`).
   - *The older agent tool* (`stored_view`, `checked_column` and `newest_views` of
     `src/agent_platform/taskviews.py`): a version of a view that names a new column, or sorts by one, does not
     fit (`checked_column` refuses the key, `stored_view` answers None) and is skipped. The tool then lists the
     owner's previous version that fits, marked `locked`, and a view that was first saved with a new column is
     not listed at all. A version whose only new value is its `group_by` is listed without grouping (`GROUP_RE`)
     and marked `locked` (`body_problem`). A locked view is refused for every change (`view_locked`).
   - In no case is a view written over, and nothing a newer client saved is lost.

   **Whom this concerns:** only a view saved with a new column, a new group or a sort by a new column after
   WM-25, read by a client older than WM-25. Every existing view, and every view that names no new value, is
   read and written by every client as today (E-76: existing saved views keep working). **No mitigation exists
   on the base, and none is added:** the tool's `hub_outdated` (`src/agent_platform/errors.py`,
   `customfields.outdated()`) tells of a hub that is older than the tool, not of a tool older than a stored
   body, and an older tool cannot be taught anything by this design; so the older tool's stale or missing
   listing of such a view is a known consequence (Consequences), ended by updating the tool. That is also why
   columns and groups may go into the view and a filter may not: a left-out column changes no row, a left-out
   filter would. **A table filter over a new field is not part of a view:** saving a view while such a filter
   is active saves the view without it, and the client says so and offers to keep the filter as a saved filter
   (the web's save dialog; `task view save` answers the filters it left out and names `task filter save`) –
   WM-25. **Group keys:** a group by `workflow_status` has the status's ID as its key for an own status and the
   category code for a default status and under the built-in workflow, where the effective `status_id` is null
   (the pattern of `view_group_key` takes both today); a group by `epic` uses the epic the hub answers for a
   task – its parent of level epic, for a sub-task its parent's parent –, the same value as the board's epic
   lane (section 3 item 6, E-58). The hub answers it as `epic_id` of the `task_row` (section 2 item 5: the same
   for every reader, derived when the row is answered, the one source for the board lane, the timeline and this
   group), added by the package of the hierarchy (WM-03); WM-25 groups the table by it and derives no epic itself. **The count in a group's header is the hub's for a group by a hub value.** On the base the grouped table forms every group in the client and counts its loaded rows, also for the groups by a hub value – topic, status, urgency, person (ADR-455 §5a); neither the owner rule, its pull request nor `frontend-logic-inventory.md` records that as open. WM-25 takes the count of a group by a hub value from the counts route the page already uses for its total – the organization's route for one organization or one workgroup, `GET /v1/me/tasks/counts` for several organizations or several chosen workgroups, as `web/src/core/tasks/counts.ts` chooses today – with `group_by` under the table's hub filters, for any choice of organizations and workgroups; while that route's counters wait (`countsPending`: more workgroups or left-out organizations than one address carries), the group counts wait with them, and nothing the base table shows is removed. **How the table gets the count of every group it shows:** the groups of a counts route are paged by `count`, while the table forms its groups over the loaded rows; so with its counters the table reads the first page of `groups` with `limit=200`, the largest page, and no further page. A shown group that is not on that page gets its count from one request to the same counts route with that group's leaf added to `where` – the leaf the table "The groups of `group_by`" of 03-api.md §4.18 names for the group's key, `{status, =, <key>}` with a status ID or a category code for a group by status among them – whose `total` is the count. **"Shown" and the bound:** a group is shown while its header (`GroupHeader`) is rendered in the window of the table or list – the sliding window the base renders, 06-web.md §5.1a and the shared `WindowedList`; a collapsed or scrolled-away part renders none. Per occasion on which the counters are read the table makes at most 20 such requests, for the headers in the window first; a header beyond that shows its count as loading and gets it when it stands in the window on a later occasion. The base's counters have no throttle of their own: they are read again when the scope, the filter, the signature of the loaded rows, an attention record or the round of the live channel changes (`web/src/ui/screens/tasks/TaskCounters.tsx`, `selectCountsSignature` of `counts.ts`), and the group counts are read again on exactly these occasions. Until an answer is there a header shows its count as loading, and a failed read as failed. This holds for the four new groups (`type`, `sprint`, `epic`, `status`) and for the base's four, which it touches with them (topic → `project`, status → `statusCategory`, urgency → `priority`, person → `assignee`). Only a group by a sealed value – a label, a custom field – is counted by the client over the loaded rows, completed by "load all", and so is every group while a filter or search over a sealed value is active, because the hub cannot count the rows such a filter leaves: the sealed-only case of the open decision D-906-11. Quick filters of a board, gadgets (section 7) and rule conditions (section 8) use the same language.
   Agent tool (agent-parity.md, "Routes and commands"): `task search`, `task filter
   save|list|show|rename|share|delete`. **A task ID inside `where`** (`parent = <id>`, `childrenOf(<id>)`,
   `linkedTasks(<id>)`) that names a task the caller cannot read is treated exactly like an unknown ID: the
   clause matches nothing, with the same answer in both cases (Context, rule 3). The plain filters and orders of the list route have their options on the
   existing `task list` (and `task overview`), each added by the package of its column; the one list of these
   options with their packages is the table "Routes and commands" of agent-parity.md, and the one list of the
   orders is the table "The values of `order`" of 03-api.md §4.18.

   **Item 6a, sessions and the query language.** The session tool `list_tasks` runs on the device
   (`src/agent_runner/queries/tools/list_tasks.py`) and gets **no `query` and no `where`**. A query must be parsed,
   its names resolved through the organization's sealed profiles and the member names, and its client rest
   evaluated over opened task texts. On a device that would be a business rule applied to content and state only
   that device holds – a `policy-check` and `local-state` in the terms of ADR-820 §2, and none of the four things
   ADR-820 §3 leaves on a device – and it would give the runner a new use of the organization key, which ADR-538
   takes off the runner (its read tools move to the central executor, ADR-538 P7). So the device stays a carrier:
   `list_tasks` keeps its parameters, and the only additions to it are the hub's plain filters in IDs and codes
   (the ones the row of the device route in 03-api.md §4.18 lists), which the runner passes to the hub
   unchanged and decides nothing about (a note for ADR-538 P7: when the read tools move to the central executor,
   `list_tasks` moves with exactly these pass-through filters and nothing of this ADR stays on a device). A query is run where the keys of a person are: by a person's browser, and by
   an agent with `agent-platform task search` – the agent of a person on their own computer, and the hosted
   orchestrator through its `run`, where the tool acts as the user's client and not as logic of the device (ADR-820
   §1). A session that needs a query asks through its orchestrator or works with the plain filters. Should the
   central executor later answer the read tools (ADR-538 P7), a query for sessions can be designed there; it is not
   part of this ADR.
7. **Text in an address.** A query text names sealed things, so the web client keeps it in the fragment
   (`#query=…`), never in the path or the query string, which reach the hub on a reload (criterion C4).

**Zero knowledge.** The hub sees the resolved tree of a search (IDs, codes, numbers, dates) as a parameter of a list
or count request and keeps of it no more than it keeps of the other filters of such a request; the query text lives
only in the client and sealed in `filter.profile`, `board.profile` and `dashboard.profile`.

**Contracts.** `query/grammar.ebnf`, `query/fields/`, `vectors/query/`; `api/workgroup-tasks.request.json`
(`where` and `direction`, WM-10) with `api/workgroup-tasks.response.json` (`order_key` of a row, WM-02 for
`order=status` and WM-03 for `order=type`)
and `api/orgs-tasks-counts.request.json` (`where`; the counts also `group_by`), `api/orgs-tasks-counts.response.json`
(`groups`), and the same in `api/me-tasks-counts.request.json` and `api/me-tasks-counts.response.json`; `api/device-workgroup-tasks.request.json` and the session tool `list_tasks` in `mcp/objects.json` gain
only the plain filters of the packages that add the columns (item 6a), no `where` and no `query`; `common.json`
(`task_where`, `query_field`, `query_op`, `query_group`); `events/filter.profile.json`; `events/objects.json`
(`view_column`, `view_group_by` and `view_group_key` gain the values of item 6; with the table's columns,
`changes/WM-25.md`); error codes of the parsers
in `query/errors.json` (`syntax`, `field_unknown`, `op_invalid`, `value_unknown`, `value_ambiguous`,
`value_archived`, `value_type`, `function_unknown`, `too_long`, `too_deep`); `changes/WM-10.md`. The fields and the
vectors are directories, so that the packages that add a column add a file and edit no shared list (ADR-027 §4):
`query/fields/<area>.json` and `vectors/query/<area>.json`, each read whole by both parsers and by the hub's
compiler.

**Bounds.** As in item 1, and 6 000 characters of `where` (a longer query is the parser's `too_long` before any
request); the hub refuses a tree beyond the bounds with `400 request_invalid`. **The statement timeout of 5 s** (`503
unavailable` beyond, never a partial answer) holds for every request with `where` or `group_by` – the task list,
the two counts routes, the board view and its column pages – and for the lanes request of a board (section 3 item 6),
with or without `where`; the base's counts request without `where` and `group_by` is unchanged. The grouped table makes at most 20 counts requests for single groups per occasion on which its counters are read (item 6).

**Alternatives.** *The text parsed by the hub:* one parser, but names are sealed, so the hub could not resolve
`status = "In Review"`. *New routes `POST …/tasks/search` and `POST …/tasks/count`:* a body has no length limit, but
they would list and count tasks a second time beside the routes that do it (REVIEW.md, "Use what already
exists"): the list of a workgroup already filters, orders and pages, and both clients already merge the lists of
several workgroups. (ADR-108 rejected one hub route over all *organizations*, and its change of 2026-12-04 kept
that rejection for the task lists only; it says nothing against a route over the workgroups of one organization,
and this design adds such routes where the hub must compute something a list cannot give – the board view, the
backlog, the timeline, section 12. A plain filtered list is not such a case.) *Everything evaluated in the client:*
no exact counts and a scan for every query. *Extending
`view.profile` with a query or a new filter:* the older web client applies a view without the parts it does not
know (item 6), and the older agent tool applies one without a filter it does not know (`filters_fit` of
`src/agent_platform/viewcheck.py` leaves such a key to `ignored_filters`), so both would apply the view without
its query and show wrong rows. (A new column or group is different: where it is left out, it changes no row.)

### 7. Reports and dashboards

**Decision.**

1. **Source: projections of the audit rows.** Every change a report needs is already an audit row of the hub's
   chain: `task.create`; `task.fields` with status, sprint, topic, points, `estimate_seconds` and
   `remaining_seconds`; `task.close`; `task.worklog` and `task.worklog_void` with the remaining estimate before and
   after (logging work is the usual way the remaining time changes); `sprint.start`, `sprint.complete`. Two
   projections [P] are written in the transaction of the audit row and rebuilt from the audit rows by `agent-hub
   rebuild-projections` (test: the rebuild equals the incremental state):
   - `work_status_change` (`org_id`, `wg_id`, `topic_id`, `task_id`, `at`, `kind` `created` | `moved` | `topic`,
     `from_status_id`, `from_category`, `to_status_id`, `to_category`);
   - `work_sprint_change` (`org_id`, `wg_id`, `sprint_id`, `task_id`, `at`, `kind` `added` | `removed` | `completed`
     | `reopened` | `estimate`, `points_delta`, `seconds_delta`).

   **Which estimate a delta follows.** `points_delta` is the change of the task's `points`. `seconds_delta` is the
   change of its **remaining** estimate (`remaining_seconds`; a task without one counts with its original estimate
   until a remaining one is set, and with 0 once it is completed) – the burndown in time is the work that is left,
   as the remaining estimate says it. A row of kind `added`, `removed`, `completed` or `reopened` carries the
   task's points and remaining seconds at that moment as its deltas; a row of kind `estimate` carries a change of
   either while the task is in the sprint, whatever caused it: the fields route, a work log (`task.worklog`) or the
   voiding of one (`task.worklog_void`). The original estimate is no series of a report.

   The rebuild covers the rows written before this ADR, so the status reports work for existing tasks. An audit
   row that the code of a previous release writes during a rollout has no projection row of its own and reaches
   the projections the same way, through `agent-hub rebuild-projections`.
   **Which rows a reader counts.** A projection row stores the task's workgroup (`wg_id`), and a report counts the
   rows of the workgroups the caller reads, exactly as every list does. A task's workgroup never changes (section
   2 item 3), so the column is the same in every row of a task and needs no second rule.
2. **The five reports** – one list everywhere (this ADR, 06-web.md §5.7, the agent tool): **burndown, burnup,
   velocity, cumulative flow, created against resolved** – each with its page `…/reports/:report` (`burndown`,
   `burnup`, `velocity`, `flow`, `created-resolved`) and each computed by the hub for a time zone the client names
   (`tz`, an IANA name; days are the reader's). Four routes answer them:
   - burndown and burnup: `GET /v1/orgs/{org}/sprints/{sprint}/report` `?tz=&unit=points|time|count` → `{days:
     [{day, scope, completed, remaining, ideal}], committed, completed, remaining, scope, added, removed}` – one
     answer for the two reports, which are two charts of the same days; the `completed`, `remaining` and `scope`
     beside the days are the sprint's newest values (of a closed sprint those at its completion);
   - velocity: `GET /v1/orgs/{org}/boards/{board}/reports/velocity` `?sprints=7` → `{sprints: [{sprint_id, committed,
     completed}], average}` over the last closed sprints;
   - cumulative flow: `GET /v1/orgs/{org}/topics/{topic}/reports/flow` `?from=&to=&tz=` → `{days: [{day, by_status:
     {<status id | category>: count}}], open}` – `open` is the number of tasks in no `completed` status on the
     last day of the answer;
   - created against resolved: `GET /v1/orgs/{org}/topics/{topic}/reports/created-resolved` `?from=&to=&tz=
     &bucket=day|week` → `{buckets: [{start, created, resolved}], totals {created, resolved, net}}` (`net` is
     created minus resolved, computed by the hub).

   **Every figure a page shows of a report is a field of its answer** (Context, the owner rule of 2026-12-10):
   the key figure of the reports page is `remaining` of `scope` for the burndown, `completed` of `scope` for the
   burnup, `average` for the velocity, `open` for the cumulative flow and `totals.net` for created against
   resolved; a client derives none of them from the series.

   **Sprint health is no report and has exactly one place: the summary of the sprint's board.** It is the object
   `sprint_health` `{sprint_id, unit, days_left, days_total, total, completed, in_progress, todo}` in the unit of
   the board (section 4 item 4), computed from the sprint's dates and the current rows of its tasks the caller
   reads – no projection, so it comes with the sprints (WM-07). The board view answers it as `summary.sprint`
   (section 3 item 5), and `GET /v1/orgs/{org}/sprints/{sprint}/health` answers the same object alone, for a
   gadget and the agent tool (`sprint health`). Everything else that shows these figures is a link to that place – the active sprint's line on the backlog
   page – or, on a dashboard, its overview level: the panel `sprint_health` shows the same figures with "Open
   board". Whether a dashboard panel may show them at all is the open decision D-906-3, which covers every
   panel whose one place is elsewhere (item 3). How the scope changed during a sprint (`added`, `removed`) is the burndown report's, not health's.

   The reports page of a project shows one figure per report, five in all (section 10); each is the link to its
   report and no second presentation of it. Where a project has several boards, the
   sprint and velocity figures are those of the board the address names (`?board=`), else of the project's first
   board by position; the sprint is that board's active sprint, else its last closed one, and without any the
   figure says "no sprint yet".
3. **Dashboards with gadgets.** A dashboard is the org-scope kind **`dashboard.profile`** (`ref` = the dashboard ID,
   org member, owned by its author like a view) `{name, shared, figures: [gadget], panels: [gadget], deleted?}` with
   a gadget `{id, type, title?, filter_id? | query?, group_by?, board_id?, sprint?, report?, topic_id?, range?}`
   (a gadget's own `query` is at most 2 000 characters – a longer query is a saved filter, named by `filter_id`;
   the sizes: section 1, Bounds).
   **What each type needs, inside the sealed schema** (`events/dashboard.profile.json`, WM-24; the hub sees
   none of it): `count`, `filter_results` and `pie` a `filter_id` or a `query` (`pie` also `group_by`); the
   sprint gadgets a `board_id` and `sprint` (`active` or a sprint ID); `report` its `report` code and what that
   report's route takes – `burndown` and `burnup` a `board_id` and `sprint`, `velocity` a `board_id`, `flow` and
   `created-resolved` a `topic_id` and a `range`; the figure `created_resolved_net` a `topic_id` and a `range`.
   `range` is `{days}` (the last 7 to 366 days up to the reader's today, the usual case) or `{from, to}` (two
   dates, at most 366 days apart, the bound of the report routes); the schema refuses a gadget without the
   fields of its type. A dashboard is a calm
   page (C2, C3, C6, C14), so a gadget has one of two forms and stands in one of two places, never in both:
   - **figures** (at most six): the summary the page opens with. Each is one value the hub delivers, with its label
     and a link to its one place: `count` (the hub's count of a saved filter or query; "Assigned to me" is the preset
     `assignee = currentUser() AND statusCategory != completed`; only a query without a client rest can be a figure,
     because a figure is a value of the hub, C14), `sprint_days_left`, `sprint_completed` (completed of total in the
     board's unit; both are values of `sprint_health` and link to the sprint's board, the place of sprint
     health), `created_resolved_net` (the hub's `totals.net` of created against resolved in a range; it links to
     that report);
   - **panels** (at most ten): the overview list of the page. Each is a row with its title and a disclosure that is
     closed when the page opens (C6; `?open=<gadget id>` opens it): `filter_results` (the first ten rows of a saved
     filter and "Show all {n}" into the task overview with that filter; `n` is the hub's count, and for a filter
     with a client rest the panel shows the base's line of searched tasks instead, D-906-11), `pie` (the first
     ten groups of the count route's `group_by` as a chart with its legend, the hub's `groups_rest` as the slice
     "Other" and `groups_total` as the number of groups; grouped by a sealed field – a label, a custom field –
     the hub has no groups, and the client counts the opened values with the bounded scan: a number of the
     client, named for the owner in D-906-11), `sprint_health` (the figures of the object `sprint_health` of item 2 – the overview level of the board's
     summary, with the link "Open board") and `report` (the chart of one of the five reports – created against
     resolved among them – with the link to it). These are the four kinds of panel; there is no fifth for one
     report. **Every panel shows something whose
     one place is elsewhere** – the rows of a filter and a pie over them (the task overview with that filter), a
     report's chart (the report's page), sprint health (the board's summary). The design takes each panel as the
     overview level of that place, with the link to it and never a second full presentation; whether that is
     allowed, or a gadget may only be a figure with a link, is the open decision D-906-3 for all four alike.

   With nothing opened the page is the summary and at most ten rows of one line each, so it passes C2 at both sizes
   whatever the gadgets hold. The hub stores no dashboard table: the gadgets read the routes above.
4. **Nothing is deleted:** a dashboard is removed from the lists by `deleted: true` as a view is; the projections
   only grow.

**Zero knowledge.** The projections hold IDs, codes, numbers and times, derived from audit rows the hub holds
already; dashboard names, gadget titles and queries are sealed in `dashboard.profile` (org key, members).

**Contracts.** `api/sprint-report.*`, `api/board-velocity.*`, `api/topic-flow.*` (`api/sprint-health.*` and the
object `sprint_health` are of section 4, `changes/WM-07.md`),
`api/topic-created-resolved.*`; `events/dashboard.profile.json`; `common.json` (`report_unit`, `gadget_type`);
`changes/WM-12.md`.

**Bounds.** A range of at most 366 days and 1 000 points per series; 20 sprints for the velocity – these the hub
enforces. 50 live dashboards per person, six figures and ten panels each are bounds of the **clients**: the body of
`dashboard.profile` is sealed, so the hub can neither count live dashboards (`deleted` is in the body) nor gadgets.
The writing client counts the person's live dashboards before it writes and refuses the 51st; the schema of the
body carries the two gadget bounds, and a reader ignores a body that breaks it, as for every sealed profile. The
same holds for the bounds inside the other sealed bodies of this ADR (ten quick filters and two pinned of
`board.profile`, ten former keys of `topic.work`, the lengths of names, descriptions and queries); the hub bounds
only the size and the number of events as for every kind (03-api.md §10). Under these bounds the largest body of
every sealed profile stays below the size the hub takes (the table of section 1, Bounds).

**Commands** (agent-parity.md, "Routes and commands"): `report burndown|burnup|velocity|flow|created-resolved`,
`dashboard list|show|create|edit|share|delete` (`edit` adds, configures, moves and
removes gadgets, as the web page does); each prints the hub's figures in its one JSON object, as every command
of the tool does.

**Alternatives.** *Snapshot tables written by a daily job:* a second copy of what the audit says (E-67), wrong for
every time zone but one, and empty for the past. *Reports computed in the client from the audit rows:* against E-58,
and a member may not read every audit row. *A dashboard table at the hub:* the layout is text and choice of people;
a sealed profile needs no table.

### 8. Automation rules

**Decision.**

1. **A rule is trigger → conditions → actions, in codes and IDs, and the hub runs it.** `automation_rule` (`id`,
   `org_id`, `topic_id` NULL = every topic, `trigger`, `trigger_params`, `conditions`, `actions`, `enabled`,
   `version`, `created_by`, `created_at`, `updated_by`, `updated_at`, `archived_at`); name and description are sealed
   in the org-scope kind **`automation.profile`** (`ref` = the rule ID, org admin) `{name, description}` (name 1–60
   characters on one line, description at most 500).
2. **Triggers** (closed catalog): `task.created`, `task.status_changed` (`from`, `to`: status IDs or categories),
   `task.assigned`, `task.field_changed` (`field`: `urgency`, `points`, `sprint`, `parent`, `due_date`,
   `start_date`), `task.linked`, `children.all_completed` (the last open child of a task entered a `completed`
   status), `pr.opened` (a pull-request link of the task was registered), `pr.merged` (a device reported the outcome
   `merged` of a link of the task, `POST /v1/device/pr-outcomes`), `agent.finished` (the task's attention record left
   `working` for `done`), `sprint.started`, `sprint.completed`, `due.reached` (the hub's daily job, for open tasks
   whose `due_date` is the current UTC day).
3. **Conditions**: a hub predicate of section 6 (`where`, hub fields only, evaluated on the task of the trigger) and
   the codes `no_agent_working` and `actor_is_person`. A condition over a sealed value is not offered: the hub cannot
   read it. **A rule names no task.** Every member reads the rules, so a rule must not carry the ID of a task:
   the fields and functions whose value is a task – `parent`, `epic`, `key`, `childrenOf()`, `linkedTasks()` – are
   not allowed in a rule's condition (`400 request_invalid` with the pointer; a field file marks them `task: true`
   – the marker is part of the field-file schema of the query core, WM-10, which sets it on its own
   `linkedTasks()`; the package of the hierarchy, WM-03, sets it on `parent`, `epic`, `key` and `childrenOf()` –,
   and the hub refuses every such field in a rule), with one form that names none: `parent IS EMPTY` / `IS NOT
   EMPTY`. A rule for the children of one epic is a rule on a label or a sprint instead. With no task ID in a rule
   there is also nothing to check about tasks its author cannot read when it is saved. The rule holds the resolved tree (IDs and codes), not a text; the rule dialog and `automation show` write
   it as a query by putting the names back for the IDs with the query module of section 6, and take a query the
   admin types the same way in the other direction. So the editing of conditions needs that module in each client
   (the package order follows from it); a rule with no condition, or with the two codes only, needs none.
4. **Actions** (closed catalog, in order): `transition` (to a status or a category, with the workflow's checks),
   `assign` (a user, `owner`, `trigger_actor` or nobody), `set_field` (urgency, points, sprint, a date as an
   offset from the day of the run – not the parent, which would name a task; a sprint is named as none, or as `active` or `next` **of one board the action
   names by its ID** – a topic may have several boards, so the board is required, `next` is that board's first
   `future` sprint by position, and a board without such a sprint, or a task of another topic, makes the action
   fail with `sprint_missing`, recorded in the run; on a sub-task or an epic the sprint is not set and the action is
   `skipped`, section 4 item 2), `add_watcher`, `notify` (assignee, owner, watchers or
   named users; a content-free notification `automation.notice` whose reference is the rule; a named recipient who
   does not read the task at the time of the run gets nothing and is recorded in the run as `skipped`, rule 3 of the
   Context) and **`offer_agent`**. No action writes a text: a title, a comment or a prompt is a signed, sealed event
   of a person or a device, which the hub cannot write.
5. **"Offer to start an agent."** The hub never starts an agent from a rule. `offer_agent` records an offer
   (`task_offer`: `id`, `task_id`, `rule_id`, `run_id`, `offered_at`, `answered_at`, `answer` `started` |
   `dismissed`, `answered_by`) and notifies the assignee, else the owner, when that person may write the task
   (`task.agent_offer`; otherwise the offer only shows on the task page). The task page and the
   notification show "No agent is working on this task. Start one?" with "Start agent" – the existing start, the
   person's own first prompt (ADR-107 §5) – and "Not now"; `POST /v1/tasks/{task}/offers/{offer}/answer` records the
   answer. An open offer ends when an agent starts on the task by any way: the hub sets the answer `started` and
   writes the audit row `task.offer_answer` for it, as for an answer by the route, in the transaction of the
   start and with its actor. `answered_by` is the person of the starting prompt: the user who wrote it, or – when
   an agent wrote it for a person – the person it acts on behalf of (the `on_behalf_of` of its audit rows; the
   audit row's actor is then that agent). **With the switch off** this still happens: an offer that stays open
   on a task whose agent runs would be a false statement the moment the switch turns on again, so ending it is
   integrity of data that exists (section 11 item 2), while no new offer is written.
6. **Where and as whom a rule runs.** The change that triggers a rule writes an `automation_event` row in its own
   transaction; the hub job `work.automation` (a `Job` of `src/agent_hub/jobs/runner.py` needs its `interval_seconds`: `work.automation` and `work.workflow_change` run at most 5 seconds apart, so a rule such as "pull request merged → done" acts within about that delay after its event, and `work.due` at most an hour apart, acting once per UTC day. Each of its two acts has its own record of "once", which survives a restart: for the notification the kept `notification` rows of the kind `task.due` it wrote for that task and day, which exist only for an assignee who reads the task and record nothing else; for the trigger `due.reached` the kept `automation_event` row itself, which the job writes for every open task whose `due_date` is the current UTC day, whether it has an assignee or not – at most one per task and UTC day, by the unique index `automation_event_due_once` (`task_id`, the UTC day of `created_at`) where `trigger` is `due.reached`; a later pass of the job on that day inserts with `ON CONFLICT DO NOTHING` and adds none, so a rule on `due.reached` runs once per task and day) takes the events in order per organization, outside any request, and
   runs each matching enabled rule in one transaction per rule and task. The actions of a rule name exactly the task of
   its trigger (for `children.all_completed` the parent, for a sprint trigger each task of the sprint). What the hub
   itself does as a consequence of such a change happens as for a person's change and under the same rights: when
   a rule sets a parent's sprint its sub-tasks follow (section 4 item 2), as far as the rule's author may write
   them, each with its own audit row that names the run.
   **Rights: a rule acts with the rights of its author**, the person who last saved it (`updated_by`), checked at
   every run: it changes a task only while that person is an active admin of the organization and may write the task
   (`task:write`). Where the author may not write the task, the rule changes nothing there and the run is recorded
   with the result `not_permitted`; a rule never reaches a workgroup its author could not change by hand. The
   platform is deliberately not the actor: a session acts as the agent of its task inside that task's workgroup
   ([E-72](../KONZEPT.md#e-72), ADR-636), while a rule spans every topic and workgroup of an organization, and one
   admin's rule must not move tasks that admin has no access to. A rule whose author left the organization or lost
   the admin role stops acting (`not_permitted`) until an admin saves it again, as a working mode ends when its
   chooser loses write access (ADR-098). Audit rows of a rule's changes carry `actor_kind: automation`, `actor_id` =
   the rule ID, `on_behalf_of` = the author and, in their detail, `rule_run` = the run ID; `actor_in` of a
   transition is evaluated for the author. **What the new actor kind changes, all with the rules (WM-14):** the
   kind is added to `ACTOR_KINDS` in `src/agent_hub/audit/chain.py` and to the set `AGENT_ACTORS` there – the
   check of `validate_row` admits `on_behalf_of` only for the kinds of that set (today `main_agent` and
   `subagent`), and a rule acts on behalf of its author exactly as they do –; to the `actor_kind` enums of
   `contracts/api/org-audit.response.json`, `contracts/api/me-audit.response.json` and of `list_audit` in
   `contracts/mcp/objects.json`; to the CHECK of `hub.audit.actor_kind`; and to the web client's word for an
   actor and the agent tool's entry for one (below). `contracts/common.json` holds no actor kinds. The agent tool keeps two copies of the
   agent kinds, `AGENT_ACTORS` in `src/agent_platform/inbox.py` and in `src/agent_platform/taskhistory.py` (whose
   `person` of a row is `on_behalf_of` for those kinds), and the web client names an actor by the catalog key
   `audit.actor.<kind>` (`web/src/ui/screens/audit/AuditView.tsx`) and knows the agent kinds in two more places,
   `AGENT_KINDS` of `web/src/core/tasks/history.ts` (line 140) and the branch for `main_agent` and `subagent` in
   `who` of `web/src/ui/task-tabs/history/HistoryTab.tsx` (line 149). **A rule is no agent in any of them:**
   - the agent tool (WM-14): the output of the tool and the entry of `task history` are what
     `src/agent_platform/guide.md` ("Output"), `src/agent_platform/taskhistory.py` and ADR-455 §1 define; this
     design changes neither, except that the entry of a rule's row also identifies the rule and its run (keys
     named by WM-14, package rule 16), as the status note of ADR-455 records. For an agent's row `audit_actor` of `taskhistory.py` (lines 134–142) answers
     `actor` = the name of the person of `on_behalf_of`, and `by_agent` true. **Decided here:** a rule's row
     keeps that shape for its author – `actor` is the name of the person of `on_behalf_of`, the rule's author,
     so "`actor` is the name of the person" of ADR-455 §1 holds unchanged –; `by_agent` is false, because the
     kind gets a branch of its own and is **not** added to the tuple `AGENT_ACTORS`, which also sets `by_agent`
     (line 141); and the entry of such a row identifies the rule and the run, as said above.
     `inbox.py` lists what agents did for a person and stays as it is;
   - the web client (WM-15): the catalog key `audit.actor.automation`, and a branch of its own for the kind in
     `history.ts` and `HistoryTab.tsx` (the author named, the entry marked as a rule's and not as an agent's),
     without adding the kind to `AGENT_KINDS`.

   **What the readers show, and who builds and tests it.** The audit page names the *actor* in words
   (`audit.actor.<kind>`) and shows the *action* as its code (`<code>{row.action}</code>` in `Row` of
   `web/src/ui/screens/audit/AuditView.tsx`, lines 379–380); this design leaves that page as it is, so only the
   new actor kind needs its word there. The History tab and `task history` read the task's own actions only
   (`action=task`: `web/src/core/tasks/history.ts`, `src/agent_platform/taskhistory.py`), and on the base they
   show `task.create`, `task.fields`, `task.close`, `task.link` and `task.unlink`; the configuration actions of
   this ADR never appear there. How a new audit detail or a new `task.*` action appears as an entry – in the
   History tab in words, in `task history` by the existing rules of its module – is presentation that its
   owning package settles, and who builds and tests which entry is package rule 16: the entries of the new task
   fields and actions WM-25; the entries of an offer and the presentation of a rule's rows WM-15 (web) and WM-14
   (`task history`), for the kinds of row the readers show when each merges; a rule's row of a kind another
   package adds later (a rule's `task.watch`) whichever of the two merges later; the acceptance (WM-26) the
   whole once all packages are merged.

   **Every audit row a rule can cause – the complete list.** A rule's action runs through the function of the
   fields route (`agent_hub.tasks.fields.update`) and the watch and offer functions, so it writes what those
   write, with the rule as actor:
   - `task.fields` – every action that sets a field or a status;
   - `task.close` – **a `transition` into a `completed` status closes the task exactly as the fields route does
     today** (`fields.py`: `close_task`, `stop_sessions`, `audit(… "task.close" … {"by": "user"})`): the task's
     close state is set, its live sessions are stopped, and the row `task.close` is written. Both completing
     templates of item 10 do this. For a rule the detail is `by: "rule"`. **The mapping of `by` in `fields.update`:** `rule` for the actor kind
     `automation`, and `user` for every other actor, as on the base – an agent's edit through the fields route
     stays `user`, and `agent` keeps its one meaning, a task booked as done through `task.complete`
     (`agent_hub/tasks/completion.py`). **What else the close stores for a rule:** `task_transition.by_id` is
     the actor's ID (`_write_state` of `sessions/taskstate.py`), so the row of a rule's close holds the rule ID
     where a person's holds a user ID; `session_transition.reported_by` is set only for a device and stays
     NULL. WM-14 checks every reader of `task_transition.by_id` that expects a person – on the base
     `closed_rule` of `src/agent_hub/notifications/rules.py` (line 530), which notifies owner and assignee
     "except who closed it": with a rule ID nobody is left out, which is the rule of section 9 item 2 (a change
     by a rule has no acting person) – and any reader a later package of this design adds. The column `task.completed_by` keeps its three values: `completed_by()` of
     `src/agent_hub/sessions/taskstate.py` answers `system` for every actor kind it does not list, and that is
     what a rule's close stores – no person and no agent closed the task; which rule did is on the audit row;
   - `session.stopping` or `session.stopped`, one per live session of a task the rule completes (written by
     `hub_transition` with the actor it is given). This is the one way a rule stops an agent, and it is the
     existing close (section 1 item 11);
   - `task.watch` (the action `add_watcher`, and the automatic watcher of an `assign`) and `task.offer`
     (`offer_agent`);
   - nothing else: no action sets the topic, so a rule causes no topic move and no `task.key`; a rule sets no
     link (it names no task), so `task.link` and `task.unlink` never carry a rule. An `assign` and a
     change of urgency write `task.fields` alone, as the fields route does (the attention record it refreshes is
     no audit row). A transition out of `completed` reopens the task without an agent and writes `task.fields`
     alone: the base has no audit action for a reopening, and this design adds none.

   **Where `rule_run` stands:** it is a property of the audit detail, not a column. WM-14 adds the optional
   `rule_run` (a UUID) to the closed detail contracts of the rows above that are about the task –
   `contracts/audit/task.fields.json`, `task.close.json`, `task.watch.json` and `task.offer.json` – and the value
   `rule` to the `by` enum of `task.close.json` (today `user`, `hub`, `system`, `agent`), by the rule of the
   closed contract (section 11). The two session rows keep their contracts (`reason`, `model_access`,
   `model_id`): they name the rule as their actor and no run; the run is on the `task.close` row of the same
   transaction.
7. **Every run is recorded.** `automation_run` [AO] (`id`, `rule_id`, `rule_version`, `org_id`, `topic_id` – the topic
   of the run's rule, NULL for a rule of the organization, set at the insert, so that the list with `?topic=` reads
   one range of its index –, `task_id`, `trigger`,
   `event_id`, `at`, `result` `done` | `no_match` | `not_permitted` | `failed` | `loop_stopped` | `throttled`,
   `error_code`, `actions` – per action its code, its outcome and the IDs it set: a status, a user, a sprint, never
   a task; the task of a run is its `task_id` alone –, `depth`, `cause_run_id`). `GET
   /v1/orgs/{org}/automation/rules/{rule}/runs` and `GET /v1/orgs/{org}/automation/runs?topic=<id>|none` (org admin;
   the runs of one rule, and of the rules of one project or of the organization-wide rules) page the runs on tasks
   the caller reads, and the runs without a task; a run on a task the caller does not read is neither listed nor
   counted (Context, rule 3) – an admin who needs every run of a rule reads the workgroups concerned. `GET
   /v1/tasks/{task}/automation-runs` (`task:read`) pages the runs of one task; the task history shows a change of a
   rule as a rule's, with the rule named (item 6).
8. **Loop protection.** An event caused by a run carries that run and `depth + 1`; at depth 6 the run is
   `loop_stopped`. A rule does not run on a task again within one chain of causes. **The throttle counts
   triggering events, not runs:** at most 100 events per rule and 1 000 per organization in an hour start runs; an
   event beyond is recorded as one run `throttled`: for the throttle of a rule the run of that rule; for the
   throttle of the organization one run of the oldest enabled rule the event matches (`error_code`
   `org_throttle`), since a run always names a rule – an event that matches no rule records nothing. A sprint trigger is one event whatever the number of its tasks –
   at most 1 000, the bound of a sprint –, and the rule runs once per task of the sprint within that one event, so
   a rule on `sprint.completed` reaches every task of the sprint and no throttle cuts a sprint in half. A rule whose last 20 runs all failed is disabled by the
   hub (`enabled` false, audit `automation.disable` with `reason: failing`) and its author is notified.
9. **Certain data only** (REVIEW.md, "An automatic write on uncertain data"): a rule reads committed hub rows;
   `children.all_completed` is evaluated by the hub under the row lock of the parent over all its children; they
   are in the parent's workgroup (section 2 item 3), so the run listed on the parent tells its readers nothing
   they cannot see; what the rule then changes is the parent, under the rights of item 6; `pr.merged` fires only for a reported
   outcome, never for a missing one.
10. **Templates.** The rule dialog offers the three rules of the order ready to save: all sub-tasks completed → move
    the parent to its `completed` default; pull request merged → the same for the task; status enters `inProgress`
    and no agent works → `offer_agent`.

**Zero knowledge.**

| Data | Where | Who sees it in clear |
|---|---|---|
| rule structure (trigger, condition and action codes with IDs), state, versions, runs, offers | hub tables | the hub |
| rule name and description | `automation.profile`, sealed (org key) | members |

**Contracts.** `api/automation-rules.*`, `api/automation-rule-put.*`, `api/automation-rule-state.*` (enable, disable,
archive, unarchive), `api/automation-runs.*`, `api/task-automation-runs.*`, `api/task-offer-answer.*`; `common.json`
(`automation_trigger`, `automation_action`, `automation_result`); `events/automation.profile.json`; audit
`automation.put`, `automation.enable`, `automation.disable`, `automation.archive`, `automation.unarchive`,
`task.offer`, `task.offer_answer`; the actor kind `automation` of an audit row in
`api/org-audit.response.json`, `api/me-audit.response.json` and `mcp/objects.json` (`list_audit`), with
`src/agent_hub/audit/chain.py` (`ACTOR_KINDS`, `AGENT_ACTORS`) and the CHECK of `hub.audit`; the detail property
`rule_run` in `audit/task.fields.json`, `audit/task.close.json`, `audit/task.watch.json` and
`audit/task.offer.json`, and the value `rule` of `by` in `audit/task.close.json`; notification
kinds `automation.notice`, `task.agent_offer`; `changes/WM-14.md`.

**Bounds.** 200 live rules per organization and 50 per topic; 5 conditions and 10 actions per rule; the limits of
item 8.

**Routes of a rule.** `GET /v1/orgs/{org}/automation/rules` (`?topic=<id>|none`, org member), `PUT
…/rules/{rule}` (org admin; a client-chosen UUIDv7; the body gives `trigger`, `trigger_params`, `conditions`,
`actions` and, for a new rule, `topic_id` or null, which never changes afterwards – a rule for another topic is a
new rule; `enabled` is true for a new rule; `created_by`, `updated_by`, `version` and the times are the hub's),
`POST …/rules/{rule}/enable`, `…/disable`, `…/archive` and `…/unarchive` (org admin; an archived rule does not run
and comes back disabled).

**Commands** (agent-parity.md, "Routes and commands"): `automation list|show|create|edit|enable|disable|archive|
unarchive` (a rule as options or as one JSON file), `automation runs`, `task offer answer`.

**Alternatives.** *Rules run by a client or by a device:* nothing runs while no browser is open, and a device
decides nothing (E-71). *Rules that start an agent:* the hub cannot write the prompt, and an automatic start spends
a subscription without a person's decision. *The platform as the actor of a rule, in every workgroup:* simpler,
but it would let an admin change tasks through a rule that the admin may not write by hand. *An audit row for every
run:* the audit chain records writes, and it does so here as everywhere in this ADR – each change a run makes is an
audit row of the changed task that names the run, as each watch, work log or sprint start of section 4 and 9 is an
audit row beside its table. A run that changes nothing (`no_match`, `not_permitted`, `throttled`, `loop_stopped`)
is no write; the run table alone records it.

### 9. Watchers, notifications, time logging and estimates

**Decision.**

1. **Watchers.** `task_watcher` (`id`, `task_id`, `org_id`, `user_id`, `since`, `source` `manual` | `creator` |
   `assignee` | `mention` | `rule`, `ended_at` NULL, `ended_by`); one open row per task and user; unwatching sets
   `ended_at` and keeps the row (as `task_pin` does); watching again adds a row. The creator, each assignee and each
   mentioned person start watching automatically, as far as they read the task; a person who unwatched is not
   re-added by `creator` or `assignee`. Every watcher row has its audit row `task.watch` with its `source` and the watcher's `user_id`, an
   automatic one too: it is written in the transaction of the act that caused it (the creation, the assignment,
   the mention, a rule's run) with that act's actor. Automatic watching is part of the feature: while the work-management switch
   is off the hub writes no watcher row for anyone (section 11 item 2), so a task created then has no watchers
   until someone watches it. `PUT` and `DELETE /v1/tasks/{task}/watch` (`task:read`, oneself; `DELETE`
   ends the watching and removes no row), `POST /v1/tasks/{task}/watchers` `{user_id}` (`task:write`; the user reads
   the task, else `400`), `GET /v1/tasks/{task}/watchers` (paged; the task page shows the count and the first ten,
   the full list on its sub-page, section 10 item 5). (The pin of ADR-715, `hub.task_pin`, has another job: it
   orders the start tree for one person and notifies nobody.)
2. **Notifications** stay content-free rows of `hub.notification` (recipient, kind, IDs). New kinds:
   `task.assigned` (to the new assignee), `task.status` and `task.changed` (to the watchers: a transition; a change of
   assignee, sprint, parent, dates or urgency), `task.mentioned`, `task.due` (to the assignee on the day before and
   on the due day, the hub's daily job; the hub knows no person's time zone, so these days are UTC days – the job
   runs once after 00:00 UTC – and the client's sentence names the due date itself, never "today" or "tomorrow"),
   `task.agent_offer`, `automation.notice` and `sprint.state` (to the assignees
   of its tasks when a sprint starts or completes; its reference is the sprint). **A notification never reveals a
   task:** the hub writes one about a task only for a recipient who reads that task at that moment – an assignee,
   watcher, mentioned or named person who does not is skipped, and a `sprint.state` goes only to people who read at
   least one task of the sprint. The acting person is never notified of their own change – the person of the request; a change made by a rule
   has no acting person (its actor is the rule), so everyone who would be notified is, the rule's author and the
   person whose change triggered the rule included; the same holds for the existing notification of a close,
   `closed_rule` of `src/agent_hub/notifications/rules.py` (`task.reply` with `ref` `completed` to the owner and
   the assignee "except who closed it"): when a rule closed the task, the closer is the rule, nobody is left
   out, and the rule's author is notified like everyone else –; while an unread
   notification of the same recipient, task and kind exists no second one is written. Push follows the existing
   rules of 06-web.md §10.6. In the web client the sentence of a kind comes with the package that builds the pages
   of its data – `task.assigned`, `task.status`, `task.changed`, `task.mentioned` with the watchers (WM-17),
   `sprint.state` with the sprints (WM-21), `task.due` with the dates (WM-22), `task.agent_offer` and
   `automation.notice` with the rules (WM-15) – and a kind without its sentence yet shows one neutral sentence.
3. **Preferences** are stored centrally ([E-50](../KONZEPT.md#e-50)): `PUT /v1/me/settings` gains
   `work_notifications {assigned, status, changed, mentioned, due, offer, sprint, rule}` (booleans, default true;
   one key per new kind: `rule` is `automation.notice`), read with `GET /v1/me`.
4. **Mentions.** Mentions exist in the texts of one task: its prompts in the chat and the whiteboard entries of the
   task level. A whiteboard of a workgroup or of the organization gets no mentions in this design: there is no task
   whose readers would bound the recipients, and the route below is a task's. A mention is written in the sealed
   text as `@[<name>](user:<user id>)` and rendered as the person's current name. The hub cannot read the text, so
   the writer's client names the people: `POST /v1/tasks/{task}/mentions` `{event_id, user_ids (1–20)}`
   (`task:write`; `event_id` an event of this task the caller wrote; a user who does not read the task is answered
   in `skipped` and not notified – the caller named that person, so nothing is revealed); `task_mention` (`id`,
   `org_id`, `task_id`, `event_id`, `user_id`, `by_id`, `at`) keeps each once, so a repetition notifies nobody twice. The
   mention picker offers the members who read the task. (`web/src/core/github/mention.ts` has another job: GitHub
   logins in pull-request texts.)
5. **Time logging.** `work_log` (`id`, `org_id`, `task_id`, `user_id`, `started_at`, `seconds` 60–604 800,
   `created_at`, `created_by`, `voided_at` NULL, `voided_by`, `replaces_id` NULL). The row holds no workgroup: a
   log belongs to its task, and every read and sum goes through the task, whose workgroup never changes (section
   2 item 3). The note is sealed with the key of the task's workgroup, like the task's other workgroup-scope
   events. A log is never changed or deleted:
   an edit voids the row and adds one that names it in `replaces_id`. Voiding a log leaves the remaining estimate as
   it is unless the request names `remaining_seconds`. The optional note is sealed in the
   workgroup-scope kind **`task.worklog`** (`task` set, `ref` = the work-log ID, right wg write) `{note}` (at most
   500 characters). `POST /v1/tasks/{task}/worklogs` `{worklog_id, started_at, seconds, user_id?, adjust?,
   remaining_seconds?, replaces_id?}` (`replaces_id` is the edit: it voids the named log in the same transaction),
   `GET /v1/tasks/{task}/worklogs` (paged, newest first), `POST /v1/tasks/{task}/worklogs/{worklog}/void`
   `{remaining_seconds?}`
   (`task:write`; another person's log: an org admin who may write the task).
6. **Estimates.** `task.estimate_seconds` (original) and `task.remaining_seconds`, set with the fields route. Logging
   work lowers the remaining estimate by the logged time, not below zero (`adjust: auto`, default), sets it
   (`adjust: set` with `remaining_seconds`) or leaves it (`adjust: leave`). `task_row` carries `time {original,
   remaining, spent}`; `spent` is the hub's sum of the live logs. The sums over the children of a parent are
   computed on reading and therefore in the `task_reader` (`time_children`, over the task's children, as
   the progress of section 2 item 4), never in the row.
7. **Units** are presentation: both clients read and write `2w 3d 4h 30m` with a day of 8 hours and a week of 5
   days (the Jira defaults); the hub stores seconds.

**Zero knowledge.**

| Data | Where | Who sees it in clear |
|---|---|---|
| who watches which task since when and why; who logged how many seconds on which task when; estimates; who was mentioned in which event | hub tables | the hub (IDs, numbers, times) |
| the note of a work log, the text around a mention | `task.worklog` and the mentioning event, sealed (workgroup key) | readers of the workgroup |

**Contracts.** `api/task-watch.*`, `api/task-watchers.*`, `api/task-mentions.*`, `api/task-worklogs.*`,
`api/task-worklog-post.*`, `api/task-worklog-void.*`; `api/me-settings-put.request.json` and
`api/me-settings-put.response.json` (`work_notifications`); `task_row` (`watchers`, `time`) and `task_reader`
(`watching`, `time_children`; Context, "Per-reader figures"); `events/task.worklog.json`; `api/workgroup-tasks.request.json` (this section's plain filters and `order` values, as the two tables of 03-api.md §4.18 list them (the row of the task list and "The values of `order`")); `common.json`
(`notification_kind` additions, `watch_source`, `worklog_adjust`); audit `task.watch`, `task.unwatch`,
`task.mention`, `task.worklog`, `task.worklog_void`; `changes/WM-16a.md` (watchers, notifications, mentions) and
`changes/WM-16b.md` (time logging, estimates).

**Bounds.** 200 open watchers per task and 2 000 live work logs per task (`413 quota_exceeded` with the existing
scope `task`, as the links and the children of a task; its description gains them with their units – "the open
watchers of a task, in watchers" with WM-16a, "the live work logs of a task, in logs" with WM-16b); 20 people per mention request
(`400 request_invalid`, a bound of the request). No scope is added here: the new scopes of this ADR stay the four
of section 2 item 3 (`workflow`, `board`, `sprint`, `automation`).

**Commands** (agent-parity.md, "Routes and commands"): `task watch|unwatch`, `task watchers`, `task prompt`
and `whiteboard add|edit` (a mention), `task log-work`, `task worklogs` (the list, and the void of a log with the
remaining estimate), `task edit` (the two estimates), `notifications settings`. In the web client the work logs of a task have their place too
(section 10 item 5): the time-tracking block shows the three figures and "Log work", and the list of the logs –
with "Edit" and "Remove" (a void) for one's own log, and for an admin – is the sub-page of the task.

**Alternatives.** *Mentions found by the hub:* it cannot read the text. *Notification texts ("status changed to
Done"):* content at the hub; the client composes the sentence from the IDs. *Time as a custom field:* sealed, no sums,
no burndown by time.

### 10. Navigation and visual design

**Decision.**

1. **Places** (every view once, [E-61](../KONZEPT.md#e-61), ADR-642; the routes are 06-web.md §2.4 and §5.7):

   ```
   Tasks                                   (category `work`)
     ├─ All tasks                          /o/:org/tasks                       (unchanged; gains the query, saved filters)
     ├─ Projects                           /o/:org/p                           the ten newest topics, each with its open tasks
     │    ├─ every project                  /o/:org/p/all
     │    └─ one project                    /o/:org/p/:topic                    → its first view (see below)
     │         ├─ Board                     /o/:org/p/:topic/board              (?board=; one column: …/board/:column;
     │         │                                                                 every swimlane: …/board/lanes)
     │         ├─ Backlog                   /o/:org/p/:topic/backlog            (one list in full: …/backlog/all;
     │         │                                                                 every sprint: …/backlog/sprints)
     │         ├─ Timeline                  /o/:org/p/:topic/timeline           (every epic: …/timeline/all)
     │         ├─ Reports                   /o/:org/p/:topic/reports            (one report: …/reports/:report)
     │         └─ Settings                  /o/:org/p/:topic/settings           six lines: key, workflow, types, boards,
     │                                                                           rules, fields – each a link
     │              ├─ Types offered        …/settings/types                    (every type: …/settings/types/all)
     │              ├─ Boards               …/settings/boards                   the project's boards (at most ten live;
     │              │                                                            every board, archived too: …/boards/all;
     │              │                                                            one board: …/settings/boards/:board –
     │              │                                                            at most ten columns, ten quick filters)
     │              └─ Rules of the project …/settings/automation               (…/automation/all, …/automation/runs,
     │                                                                           …/automation/runs/all)
     ├─ Dashboards                         /o/:org/dashboards                  (…/all; one: /o/:org/dashboards/:dashboard)
     ├─ Pull requests, Who started whom, Whiteboards                           (unchanged)
   Organization
     ├─ Workflows                          /o/:org/workflows                   (…/all; one: /o/:org/workflows/:workflow,
     │                                                                          its statuses: …/:workflow/statuses,
     │                                                                          its transitions: …/:workflow/transitions;
     │                                                                          the resolutions: …/workflows/resolutions)
     ├─ Issue types                        /o/:org/issue-types                 the organization's own types (…/all)
     └─ Automation                         /o/:org/automation                  the rules for every project (…/all,
                                                                               …/runs, …/runs/all)
   ```

   `:topic` is the topic's ID, never its key: a path reaches the hub on a reload and the key is sealed. The two
   new routes `/o/:org/t/:task/watchers` and `/o/:org/t/:task/worklogs` are sub-pages of the task page (item 5),
   not navigation entries, and so stand in no place of this tree.
   **No entry before its page.** The five views of a project are a discovered list
   (`web/src/core/work/projectViews.ts`, ADR-027 §4): the package that builds a view's page adds its entry – Board
   with the status board, Backlog with the backlog, Timeline, Reports and Settings with theirs – and the package of
   the navigation builds the shell around whatever the list holds: the projects, a project's third level and page
   bar, and `/o/:org/p/:topic`, which leads to the project's first view in the order Board, Backlog, Timeline,
   Reports, Settings. While no view exists yet it leads to the task overview filtered by that topic
   (`/o/:org/tasks?topic=<id>`: the overview and its topic filter exist today, but its filters are not in the
   address – only `?view=` is –, so the navigation package adds the address parameter `topic` to the overview, as
   the task page's package adds `parent`), so the address never shows an empty page, and it leads to the
   board from the day the board is merged. The entries "Dashboards", "Workflows", "Issue types" and "Automation"
   come the same way, each with its page. Each view has
   one place:
   - a workflow and an own issue type belong to the organization and are shared by topics, so each is created and
     edited at its organization page; a project's settings show which workflow it uses, and which types it offers
     (a choice among the organization's types and the built-in ones), each with a link to the organization page;
     the resolutions of the organization are one list on the sub-page `/o/:org/workflows/resolutions`, linked from
     the Workflows page with their number;
   - a rule with a topic is listed at that project's settings, a rule for every topic (`topic_id` NULL) at the
     organization page "Automation"; the project page links there ("{n} rules of the organization also apply"). The
     runs follow their rules: the runs of a project's rules at the project, those of the organization's rules at the
     organization, each with its landing page of ten and its full list `…/runs/all`; the runs on one task stand in
     that task's History tab. These are the same view at another scope, each at the place of its scope (ADR-642 §1);
   - the fields of a topic keep their one place (the dialog "Fields of this topic", ADR-455 §2); the settings link
     to it.

   **The word.** The addresses say `p`, and the navigation entry, headings and buttons take their words from one
   set of catalog keys (`work.project.*`): until the owner decides D-906-1 they read "Thema / Topic", the term the
   client uses today (C10: one term per thing), and a decision for "Projekt / Project" changes those catalog entries
   and nothing else. This document says "project" for the thing.
2. **Sidebar.** From `lg` the sidebar shows, below "Tasks" while a project is open, the project (its name and key)
   and its views (those of the discovered list of item 1) as a third level of the tree; below `lg` the views are the page bar of the category
   (`CategoryNav`), and on a phone the bar stays as it is. This extends 06-web.md §12.1; no entry of the top level
   changes.
3. **Top bar.** The header keeps holding no navigation (ADR-765). It gains two actions as discovered header items
   (`web/src/ui/shell/header/work.tsx`): a search field and the primary button "Create" (their keys `/` and `c` come with the shortcuts, item 8), on a
   phone two 44 px icon controls. The search takes a key or a title text with the package that builds the header
   items (WM-18); that it also takes a query is added by the package that brings the query module to the web client
   (WM-11), which changes the same header item.
4. **Create from everywhere.** "Create" opens the one capture form (`CaptureForm`, extended by type, parent, sprint,
   points and dates) as a dialog, on a phone as a sheet, preset from where the person is (the project, the sprint,
   the parent). The existing "Capture task" buttons open the same dialog; there is no second form.
   **What `POST /v1/tasks` gains – the one list** (`contracts/api/tasks-create.request.json`; the same in
   03-api.md §4.18, in the command `task capture` and in the form):

   | Field | Package (hub, command) | In the form with |
   |---|---|---|
   | `issue_type`, `type_id`, `parent_id`, `color` (an epic's) | WM-03 | type and parent WM-18; the colour is set on the epic's page |
   | `sprint_id`, `points` | WM-07 | WM-21 |
   | `start_date`, `due_date` | WM-09 | WM-22 |
   | `estimate_seconds` | WM-16b | not in the form: set on the task page (WM-17) |

   Nothing else: a new task stands in the default status of the category it is created in – `todo` for a
   captured task, `inProgress` for a task created with its agent, as today – (no `status_id`, `transition_id` or
   `resolution_id` at creation – a status is changed by the fields route), gets its rank after the organization's
   last (no `rank`), and has no remaining estimate of its own until one is set.
5. **The task page** (`/o/:org/t/:task`, tab Details) gets two columns from `lg`: on the left the key and type, the
   title, the description, the children with their progress, the links and the custom fields of the topic; on the
   right the detail column: the status button (the lozenge; its menu lists the hub's transitions, a blocked one with
   its reason; the control that lifts a block appears with the package of its field – "Assign" and the resolution
   with the task page, "Set points" with WM-21, "Set the due date" with WM-22 –, and until then the reason stands
   alone), assignee, reporter, type, priority, labels, sprint, epic or parent, start and due date, points, time
   tracking with "Log work", watchers. Below `lg` the detail column is a compact block above the content. The
   existing parts are reused (`TaskFields`, `TaskCustomFields`, `TaskLinks`). **Who builds which field of the
   detail column:** the column itself with the status button, assignee, reporter, type, priority, labels, project
   and epic or parent comes with the task page (WM-08); sprint and points are added by the package of the backlog
   and sprints (WM-21), start and due date by the package of the timeline (WM-22), time tracking with "Log work"
   and the watchers by the package of watchers and time (WM-17) – each field appears with the package that also
   builds its picker and its hub field, and none without an owner. **Lists of the task page and their full lists
   (C3, C4):** the children show ten rows (by rank) with their progress and "Show all {n}" into the task overview
   filtered by this parent (`/o/:org/tasks?parent=<task>`), the one place of that list – no second list page and no
   `?show=` view; the watchers show their count and the first ten with "Show all {n}" to the sub-page
   `/o/:org/t/:task/watchers`; the time-tracking block shows the three figures and "Work logs" to the
   sub-page `/o/:org/t/:task/worklogs`, where the logs are listed with "Log work", "Edit" and "Remove" – both
   sub-pages built by the package of watchers and time (WM-17). The other tabs are unchanged, and the
   tab "History" stays the one place of the task's changes – the Details tab shows no activity list, only the link
   "History" (and the runs of rules on the task are entries of that tab). The status mark of the agent stays beside
   the lozenge. The change converts a page, so its package lists every piece of information and every control the
   tab has today and where each stands afterwards (REVIEW.md "Calm pages"); the plan of that inventory:

   | Today on the tab (06-web.md §5.2b) | Afterwards |
   |---|---|
   | "About this task": number, title | left, the head of the content: key (or `#number`) and title |
   | "About this task": workgroup, created by and when, last change | right, the block "Details" below the fields |
   | "About this task": the one state of the task's agent | left, in the head beside the status lozenge, unchanged |
   | "About this task": the total of the charges as a link to the tab Costs | right, the block "Details", the same link |
   | "Consumption": the figures as a link to the tab Consumption | right, behind the disclosure "Consumption", the same link |
   | "Fields": status | right, the status button |
   | "Fields": urgency, person, topic, GitHub organisation, repository with "Edit" | right, as priority, assignee, project, GitHub organisation, repository, each edited in place by the same requests |
   | "Fields": description with "Edit" | left, below the title |
   | "Model": the task's model with "Change" for the owner | right, the block "Model", the same control and texts |
   | "Custom fields and labels": the fields of the topic, "Fields of another topic", "Fields of this topic", "Check uniqueness" | left, the same panel |
   | "Custom fields and labels": the labels with "Edit labels" and "Manage labels" | right, the block "Labels", the same editor and dialog |
   | "Links": the list, "Add link", "Remove" | left, unchanged |
   | "Pull requests": the link to the tab | right, the block "Details", the same link |
   | the "being unlocked" line while the workgroup's key is missing | above both columns, unchanged |
6. **Theme and tokens.** The web client has no dark mode today; the order asks for light and dark. Package WM-04
   introduces the theme for the whole client, not for the new pages alone: the neutral and blue scales of §12.3a
   become CSS variables with a light and a dark set, surfaces use the semantic tokens `surface`, `surface-raised`,
   `border`, `text`, `text-muted`, and the theme is `system` (default, `prefers-color-scheme`), `light` or `dark` –
   a setting of the person stored at the hub (`PUT /v1/me/settings` `theme`). That is all of WM-04. The tokens of
   the work management itself are added, on top of that theme, by the package of the work kit (WM-06):

   | Token | Light (background / text) | Dark (background / text) |
   |---|---|---|
   | lozenge `todo` | `#dde5f0` / `#1d2a3d` | `#3b4658` / `#eef3fa` |
   | lozenge `inProgress` | `#d4e5ff` / `#0a4080` | `#0a4080` / `#d4e5ff` |
   | lozenge `completed` | `#dcfce7` / `#166534` | `#14532d` / `#dcfce7` |
   | over the WIP limit | `#fef3c7` / `#92400e` | `#78350f` / `#fef3c7` |
   | overdue | `#fee2e2` / `#991b1b` | `#7f1d1d` / `#fee2e2` |

   Every pair has a contrast of at least 4.5:1 (WCAG AA), checked by the accessibility pass of the end-to-end suite
   in both themes. A lozenge always carries the status name; colour is never the only signal. The eight label
   colours (ADR-455 §3) are reused for epics, own types and avatars.
7. **Icons.** The client has no icon library: `web/src/ui/shell/icons.tsx` holds own path data drawn on a 24 px grid
   with a 2 px stroke. The new icons follow the same pattern in `web/src/ui/work/icons.tsx`, with path data taken
   from **Lucide** (ISC licence, a fork of Feather, MIT), whose licence text is added to the client's third-party
   notices; no icon, logo, font or artwork of Atlassian is used, and the product never shows the name "Jira". The
   type icons are the platform's own pairing of shape and colour, chosen from its tokens and deliberately not the
   pairing a well-known tracker made familiar (a purple bolt, a green bookmark, a blue check box, a red bug): epic
   – stacked layers on `indigo-600`; story – an open book on `blue-800`; task – a circle with a dot on `gray-600`;
   bug – a warning triangle on `red-600`; sub-task – a corner arrow on `gray-500`; an own type one of 24 icon codes
   on one of the eight label colours. Priority for the four urgencies is a signal of one to four bars (low to
   urgent) in `gray-600`, the fourth level in `red-600`, never arrows in traffic-light colours. Each icon has an
   accessible name and stands beside or in place of a word that says the same; the design acceptance of WM-06 checks
   the set against this rule. An avatar is the person's initials on one of the eight colours, chosen by the user ID;
   there is no picture upload.
8. **Keyboard shortcuts** (`web/src/core/shortcuts/`, one registry): `c` create, `/` search, `j` / `k` next and
   previous row or card, `o` or Enter open, `.` the command palette (also Ctrl+K / ⌘K), `e` edit, `a` assign, `i`
   assign to me, `w` watch, `g` then `b` / `l` / `t` / `r` board, backlog, timeline, reports, `?` the list of
   shortcuts, Escape close. A single-key shortcut is inactive while a text field, the terminal or a dialog's text
   input has the focus, and all of them can be switched off (`PUT /v1/me/settings` `shortcuts`, WCAG 2.1.4).
   **One owner of every binding:** the registry and all bindings are built by the package of the shortcuts
   (WM-23), `/` and `c` included; the header items of the navigation package (WM-18) come without a key, and
   WM-23 binds the two keys to them. No key is bound in two places.
9. **Command palette.** Lists the actions for the focused or open task (the hub's transitions, assign, sprint,
   watch, log work, copy key, copy link), the places of the tree and a jump to a key; it is a dialog with a filtered
   list of at most ten entries.
10. **Bulk edit.** The table of the task overview and the full backlog list get row checkboxes and a bar for the
    chosen rows (at most 100). **The one list of what a bulk edit changes**, the same in the web client and in `task
    bulk` of the agent tool: status, assignee, sprint, urgency, parent, points, labels (add and remove), a custom
    field of the tasks' topic, and watch. There is
    no bulk route: the client sends the existing request of each change once per task, one task at a time – `PUT
    /v1/tasks/{task}/fields`, the watch route, a new `task.fields` event –, as the inline edit of the table and the
    import do (ADR-455 §2, §7), waits out the hub's rate limit as the import does, and can be stopped between two
    tasks. A dialog names the changes before they are sent and shows the result per task afterwards (changed, or the
    hub's refusal in the words of the error catalog); a task the person may not write is refused by the hub like
    every single edit, and so is a sprint for a sub-task or an epic (`400` at `/sprint_id`; the web client tells the two
    by the task's level: "A sub-task follows its parent's sprint" and "An epic is in no sprint"; `task bulk`
    answers the hub's code and the refused field's pointer in that task's result, agent-parity.md,
    "Refusals a command opens"; section 4 item 2) – that task's result, while the other tasks are changed.
11. **Calm pages** ([E-70](../KONZEPT.md#e-70), C1–C14). A board, a backlog and a timeline are work surfaces, and
    they are calm pages all the same; no route is added to `web/e2e/volume/calm-allow.ts`. **Every full-list
    sub-page of this design is the shared full-list shell** (`FullListPage`) **with its search and its sort**
    (C4) – a full list without a search or a sort is a defect. **One rule for the order, in the form of ADR-455
    §5:** the default order of a full list is the hub order of its route, exactly as 03-api.md §4.18 states it
    in the row of that route ("Order, one rule for every list of this section" there): by rank – a column, a
    list of the backlog, the epics of the timeline; by `position` – the statuses (category, then `position`) and
    the transitions of a workflow, the resolutions, the types a topic offers, the boards of a topic, the sprints
    of a board; newest first, which is the base's rule (02-data-model.md §1 principle 5, 06-web.md §12.4: the
    time the row was created descending, then the ID descending), by the time column the list's table has – by
    `created_at` the workflows (`workflow`), the own issue types (`issue_type`), the rules (`automation_rule`)
    and the work logs (`work_log`), by `at` the runs (`automation_run`, which has no `created_at`) and by `since`
    the watchers (`task_watcher`). The lists by rank and by `position` are not newest first, on purpose and
    beside the exceptions principle 5 documents: their order is one a person sets (a rank, the order of a
    workflow's statuses and transitions, of the resolutions, of a topic's types, boards and sprints), and a list
    by creation time would not show it. **The lists without a hub route take the client's order under
    the same base rule:** the dashboards and the saved filters are sealed events and are listed newest first by
    the hub time of the object's first event, then its ID descending. The projects of `/o/:org/p` and
    `/o/:org/p/all` are the hub's list of the topics' configuration in its order (`topic_id` descending: the
    newest project first; section 1 item 16); the lanes of `…/board/lanes` stand in the hub order of
    the lanes route (`count` descending, then `key`, the lane without a value last; section 3 item 6). A paged
    full list shows the pages it has loaded, and "Load more" loads the next one (06-web.md §12.4: no automatic
    infinite scroll, never all pages in a loop). **The one hub sort is the task list's existing `order`:** it
    gains values and the parameter `direction` (the one list: the table "The values of `order`" of 03-api.md §4.18; section 6 item 5), and every sort of tasks by a hub value – a query's `ORDER BY`, a column of the table, a
    full list of tasks – is a request with it; no client sorts loaded rows by a hub value, and no other route
    gains an `order` parameter. **A sort or a search by a sealed value runs in the client:** by a title, a label
    or a custom field over the tasks the bounded scan has read, and by the sealed name of an object over the
    rows of a configuration list – over the whole list where the route answers it whole, else over the loaded
    rows with "load all" and their count (ADR-086, ADR-455 §5), as the task table does today. These are
    sealed-only cases of the open decision D-906-11. The full lists of configuration objects offer the hub order
    of their route and, as their only further sort, the sort by name; none sorts by a hub value in the client.
    The statuses and the transitions of a workflow come whole with the
    read of that workflow, live and archived together and bounded at 100 and 400 stored objects (section 1,
    Bounds); the resolutions page reads the organization's list with `?archived=true` in one request with
    `limit=100` – at most 100 are stored, and the limit of a page goes up to 200 (03-api.md §4.18) –, never page
    after page in a loop (06-web.md §12.4). So the sorts of 06-web.md §5.7 on these three sub-pages run over the whole list, and each shows its
    archived objects behind the filter "Archived". Where the default order is one a person sets (rank, a workflow's
    or the organization's order, a project's order), reordering is offered only in that order.

    | Page | Opens with (C14) | Lists on the landing page (C2, C3) | Full list (C4) |
    |---|---|---|---|
    | Board | to do, in progress, completed (the hub's `by_category`), and on a scrum board the sprint health – completed of total in the board's unit and days left (`summary.sprint`; this is the one place of sprint health) | each column its first ten cards by rank and "Show all {n}"; with swimlanes the page lists the lanes instead – the view's first ten in the hub order, each a disclosure with its name and count, all closed when the page opens (C2 is measured with nothing expanded; `?lane=` opens one, C6), and "Show all {n}" with the hub's `lanes_total` to `…/board/lanes`; on a phone one column at a time, chosen in a segmented control with counts | `…/board/:column` |
    | Backlog | tasks and their estimate (the board's unit) in the backlog (`backlog.count`, `backlog.estimate`), in the next sprint (`count` and `estimate` of the first future sprint of the answer), sprints planned (`sprints_planned`, the hub's number of the board's future sprints) | the active sprint as one line – its name and the link "Open board", where its health stands –; the next sprint and the backlog with ten rows each; further sprints as disclosures | `…/backlog/all?sprint=` |
    | Timeline | epics open, due in the window, late dependencies (`summary.epics_open`, `due_in_window`, `late_links`) | ten epics by rank and "Show all {n}" (the timeline's `total`); per epic a closed disclosure with its first ten children by rank and "Show all {n}" (`readers[].children.total`) | `…/timeline/all` (epics); the children of an epic: the task overview filtered by that parent |
    | Reports | one key figure per report – five: burndown, burnup, velocity, cumulative flow, created against resolved –, each the link to its report | no list; a chart opens on the report's own sub-page, which a person opens on purpose | `…/reports/:report` (the chart with its data table behind a disclosure; a table of more than ten rows shows ten and "Show all {n}" in place, C6) |
    | Projects, Dashboards, Workflows, Issue types, Automation (rules), runs of rules | their counts – the `total` of the hub's list for projects (the list of the topics' configuration), workflows, issue types, rules and runs; for dashboards the number of opened `dashboard.profile` events that are not deleted, which the hub cannot count because `deleted` is sealed (D-906-11) | ten rows – the first ten of the hub's list in its order, a project's row with its `open_tasks` – and "Show all {n}" with the same number | `…/all` (the runs: `…/runs/all`) |
    | One workflow (`/o/:org/workflows/:workflow`) | statuses, transitions (`live_statuses` and `live_transitions` of the workflow's read, the hub's numbers of its live objects), projects that use it (the `total` of `GET …/topics/work?workflow=<id>`) | two lists: its first ten statuses in the hub order (category – to do, in progress, completed –, then `position`) and its first ten transitions by `position`, each with "Show all {n}" (the same two numbers) | `…/:workflow/statuses` (up to 30 live, grouped by category, with add, rename, order, archive and – behind the filter "Archived" – restore; at most 100 stored, live and archived together) and `…/:workflow/transitions` (up to 200 live as a table with search and filters by from and to status, with add, conditions, archive and – behind the filter "Archived" – restore; at most 400 stored, live and archived together) |
    | Resolutions (`/o/:org/workflows/resolutions`) | – (a full-list sub-page of Workflows) | – | itself: at most 20 live rows by `position` and "Done"; the archived ones behind the filter "Archived" (at most 100 stored, live and archived together) |
    | Project settings (`…/settings`) – one version, here, in 06-web.md §5.7 and in the package | – (the page is its own summary) | no list: six lines, each a value and a link – the key (the prefix; the line opens the dialog "Key of this project", where an admin starts the keys and sets or renames the prefix – the old prefix stays among the former keys), the workflow in use (to its page; a pending change), the types offered (their number: `offered` of the read of the topic's types; to `…/settings/types`), the boards (their number: `live` of the read of the topic's boards; to `…/settings/boards`), the rules of the project (their number: the `total` of the rules list with `?topic=`; to `…/settings/automation`), the fields of the topic (to the existing dialog) | – |
    | Boards of a project (`…/settings/boards`) | boards, archived boards (`live` and `archived` of the read of the topic's boards) | the live boards, at most ten by their bound, each a row to its settings, and "Create board"; the computed default board is the one row while none is stored | `…/settings/boards/all`: every board, the archived ones behind the filter "Archived" with "Restore" |
    | Types offered (`…/settings/types`) | types offered, types hidden (`offered` and `hidden` of the read of the topic's types) | the first ten types in their order with "Show all {n}" (the number of rows of the list, which the route answers whole) | `…/settings/types/all` (up to 105: the five built-in and the organization's own, at most 100 stored, live and archived together; with order and hide) |
    | One board's settings (`…/settings/boards/:board`; the board is in the path) | mode, statuses in no column (the board's `mode`; the entries of `unmapped_status_ids`, a list answered whole) | two lists that cannot exceed ten rows by their bounds: the live columns (at most ten per board, each row naming its statuses, edited in the row's dialog) and the quick filters (at most ten); "Archive board" | none needed: both lists are bounded at ten, and an archived column is not listed because archiving a column is final (section 3 item 4; a board stores at most 50 columns, live and archived together) |
    | Sprints of a board (`…/backlog/sprints`) | – (a full-list sub-page of the backlog) | – | itself: every sprint of the board – future, active, closed, archived – with the filter by state and "Restore" on an archived one |
    | Task page: children, watchers, work logs | the task's own fields | ten children and "Show all {n}" (`reader.children.total`), ten watchers and "Show all {n}" (`task_row.watchers`); the logs as a link without a number | the task overview filtered by the parent; `/o/:org/t/:task/watchers`; `/o/:org/t/:task/worklogs` |
    | Board: one column, the lanes (`…/board/:column`, `…/board/lanes`) | – (full-list sub-pages) | – | themselves, windowed: the column by rank from the column route, the lanes in the hub order from the lanes route, each paged, the next page with "Load more" (06-web.md §12.4) |
    | One dashboard | its figure gadgets, at most six, each a value of the hub (section 7 item 3) | its panel gadgets, at most ten rows of one line, each a disclosure closed when the page opens; an opened `filter_results` panel shows ten rows and "Show all {n}" | the task overview with the panel's filter; a report's own page |

    Measured with nothing expanded (C2), a board is its summary, its filter bar and ten cards per column (a card is
    at most 96 px high from `md` and 72 px on a phone, so ten fit the limit with the shell); a dashboard is its
    summary and at most ten lines. A board with more columns than fit scrolls inside its own box, marked
    `data-scroll-ok` with the reason "board columns" (C12 allows a box marked on purpose); the document never scrolls
    sideways. Filters follow C5 on every page; for the board section 3 item 8a names the three visible controls and
    what stands behind "More filters". Names stand instead of IDs (C9), statuses are words (C8), times are relative
    (C7). Dragging works within the shown rows and on the
    full-list sub-pages; a card dropped on a column beyond its tenth row is placed by rank and counted.
12. **One place.** Every route of item 1, with each of its sub-pages, is added to `web/tests/ui/one-place.test.tsx`
    as the one place of its view by the package that builds it – and, by the same package, to the hub's list of
    web routes (`SPA_ROUTES` of `src/agent_hub/static_routes.py`, ADR-642 §5 and ADR-796 §5: the hub serves a
    listed page route with `200` whatever the feature switch says, and an address it does not list is answered
    with the page and the status `404` on a reload), to the list IDs of `web/src/core/lists/ids.ts` and to the
    `COVERS` of a volume spec, as do the new header items and settings sections (package rule 8): the projects and their full list; a project's board
    and each column; the backlog and its full lists; the timeline and its full list; the reports and each report;
    the project settings, the types offered with their full list, the boards of a project with their full list
    and one board's settings; the full list of a board's sprints (`…/backlog/sprints`); the rules of a project with their full list, their
    runs and the runs' full list; the dashboards, their full list and one dashboard; the workflows, their full list
    and one workflow with the full lists of its statuses and of its transitions, and the resolutions; the issue types and their full list; the watchers and the work logs of
    a task (`/o/:org/t/:task/watchers`, `…/worklogs`); the children of a task, whose full list is the task overview
    with the filter `parent` – an existing place, so the task page holds its overview level and a link, and the
    package of the task page adds that filter to the overview; the organization's rules with their full list, runs and
    the runs' full list. A figure gadget is a link whose label is the one figure of the place it leads to (ADR-642
    §1); a panel gadget is the overview level of the place it names – the task overview with a saved filter (its first
    ten rows, or a pie over them), a report's page (its chart) or the summary of a sprint's board (sprint health)
    –: its beginning or its figures and a link, as
    a landing page's overview is of its sub-page (06-web.md §12.3b), never a second full presentation; a dashboard
    holds each such place once. This reading of E-61 for all four kinds of panel is the open decision D-906-3,
    option (a); with option (b) the panels become figure gadgets with links.
13. **Accessibility.** Semantic lists and buttons for cards and rows, visible focus, names for every icon control,
    the keyboard drag of section 3, live regions for moves and refusals, AA contrast in both themes, targets of at
    least 44 px, `prefers-reduced-motion` respected (no drag or drop animation), no function on hover only.

**Contracts.** `api/me-settings-put.request.json` and `api/me-settings-put.response.json` (`theme`, `shortcuts`);
`enums/ui-views.json` (the view types of the new pages for the UI health counters: each web package adds the view
type of the pages it builds – `work.projects` WM-18, `work.settings` WM-19, `work.board` WM-20, `work.backlog`
WM-21, `work.timeline` WM-22, `work.reports` WM-13, `work.automation` WM-15, `work.dashboard` WM-24 – in its own
contract commit); `changes/WM-04.md`, `changes/WM-23.md`.

**Alternatives.** *Dark mode for the new pages only:* two looks in one app. *An icon package as a dependency:* the
client's pattern is path data in the shell chunk; a package adds weight for some thirty icons. *The allow-list for the
board:* the list only shrinks; ten cards per column with the full column one click away keep the board usable and
calm. *A second header row for the project:* navigation in the header, which ADR-765 removed.

### 11. The feature switch per environment

**Decision.**

1. **One switch in a versioned file.** `src/agent_hub/features.json` (schema `features/v1`, read by
   `agent_hub.features`; a form error fails the hub's start) holds per feature the pattern of ADR-871 §6:

   ```json
   {"schema": "features/v1",
    "features": {"work_management": {"environments": {"dev": true, "stg": false, "prd": false, "local": true}}}}
   ```

   The environment is derived from the host of `AGENT_HUB_PUBLIC_URL` by the rule of
   [ADR-758](758-three-environments-each-follows-its-branch.md) §1 that `agent_runner.github.approval_policy.environment_of`
   already implements (`dev-…` → `dev`, `stg-…` → `stg`, the production host → `prd`); the hub cannot import the
   runner's module, so `agent_hub.features.environment_of` is its twin, and one vector list is tested against both.
   A hub on an address or on `localhost` (development and the test suites) is `local`. This is the existing mechanism
   with one addition: the approval gate "runs no gate" outside the three environments, while a product feature needs
   a defined value there.
2. **The hub is the switch, and the switch gates what people and agents can reach, not what the hub keeps.**
   - **Gated** – off means: the hub answers the new routes of this ADR `404 not_found` – as pull request #914
     builds it, the app is made without the routes of a switched-off feature (`served_routes`, called in
     `create_app`), so such a path is an API path no route serves and no handler of the feature exists to run –; it
     refuses the new fields and parameters of existing routes (`POST /v1/tasks`, `PUT /v1/tasks/{task}/fields`, `PUT
     /v1/me/settings`, `where`, `group_by` and the new filters and orders of the list and count routes) with `400
     request_invalid`, and leaves the new fields out of its answers; it refuses the new event kinds with
     `kind_not_allowed`; it writes no automation event, runs no rule, runs neither `work.automation` nor
     `work.due`, writes no notification of a new kind and no watcher row (automatic watching is part of the
     feature, section 9 item 1).
   - **Integrity that never switches off**, because it protects data that exists once the switch has been on: the
     transition checks and conditions of a task in a topic with an own workflow (a `PUT …/fields {status}` of any
     client is checked as section 1 item 9 says, also with the switch off); the refusal of a status change while a
     workflow change of the topic is pending; the job `work.workflow_change`, which finishes a change that was
     started – a pending change never stops half-way because the switch turned; **while the switch is off, a condition whose satisfying
     field is a field of the feature is not checked**, because that field is refused then and nobody could
     satisfy the condition – of the catalog of section 1 item 7 these are `resolution_required` (`resolution_id`;
     a task completed through `PUT …/fields {status}` gets the built-in resolution "Done", as under the built-in
     workflow), `points_required` (`points`) and `due_date_required` (`due_date`); the others stay checked:
     `assignee_required` (the existing field `assignee_id`), `children_completed` (no field satisfies it – the
     children are completed), `no_agent_working` and `actor_in`. Each package that adds such a condition tests
     the exemption (WM-02, WM-07, WM-09) –; the triggers of section 2 item 9 (a valid
     status, a key, the topic of sub-tasks, the sprint, parent and child in one workgroup); closed ⇔ `completed`;
     an open offer of a rule ends when an agent starts on its task (section 8 item 5), so no offer outlives the
     state it asked about.
   - **Maintained whatever the switch says**, because the migrations run in every environment and a task must be
     complete the moment the switch turns: every task has a `rank` (the migration ranks the existing tasks, the
     trigger `task_rank_assign` every new one); `status_at` is set by the migration for existing tasks – the time of the newest audit row of a status change of the task (`task.fields` with a status, `task.close`) where one exists, else `closed_at` of a closed task, else `created_at` – and by the
     trigger `task_status_sync` on every change of `status` or `status_id`; `status_id` stays NULL, which is the valid status of every task
     in the default workflow; the two projections of section 7 are written with every audit row and were rebuilt
     from the rows of the past. The new columns `issue_type` (default `task`), `parent_id`, `sprint_id`, `points`,
     the dates and the estimates keep their defaults, since nothing can set them. **Keys:** a topic whose keys
     were started keeps giving every task that gets the topic its next number, whatever the switch says (section 2
     item 6); the switch gates only the start of keys (section 2 item 8), the key routes and the user interface. So
     in an environment where the switch was never on no topic has keys and nothing is numbered, and after a switch
     off and on again no task of a started topic is without its number.

   So the tables of configuration (workflows, boards, sprints, rules, own types, key counters) and of use (watchers,
   work logs, offers, runs, key rows) are empty while the switch has never been on, the task columns and the
   projections are filled, and **switching on needs no data step**. Switching off again later hides everything and
   keeps every row; tasks keep the status IDs, types, parents, sprints and keys they were given, and the integrity
   above goes on: `PUT …/fields {status}` from any client moves a task to the default status of the category, checked
   against its workflow.
3. **Clients read it from the hub.** `GET /v1/config` gains `features {work_management: bool}`. The web client hides
   the navigation entries, header actions and routes of this ADR while it is false (a route then shows the not-found
   page); the agent tool learns the switch the same way, from `features.work_management` of its own signed `GET
   /v1/config`, once per command run ("The extension points as built" below): while it is false – or the hub is an
   older one without `features` – a command ends with the sentence that this hub has work management switched
   off, before any request to a route of the feature. Neither client holds a switch of its own,
   so nothing is configured per device ([E-50](../KONZEPT.md#e-50)).
4. **Tests** run both states: the hub fixture names the environment, and every package tests its routes switched on
   (`local`) and the `404` and the unchanged old behaviour switched off.
5. **Switching on later** is a one-line change of `features.json` in a pull request of its own: `stg` after DEV has
   run the whole feature (package WM-26), `prd` after STG. An environment follows its branch (ADR-758), so the
   release pull requests carry the switch along `develop` → `staging` → `main`.

**Contracts.** `api/config.response.json` (optional `features`); `vectors/environment/hosts.json`;
`api/objects.json` (`task_reader`); `changes/WM-01.md`. **Where a vector file of this ADR lives:** every file
directly in `contracts/vectors/` is a crypto vector – the runner's copy must hold a generated section for it and
the web crypto suite must consume it (`tests/platform/runner/crypto/test_runner_vectors.py`,
`web/tests/core/crypto/vectors.test.ts`). The vectors of this design are none of those and therefore stand in
sub-directories, which that guard does not read: `contracts/vectors/environment/hosts.json`,
`contracts/vectors/rank/midpoints.json` and `contracts/vectors/query/<area>.json`; each is read by its own tests.

**The extension points as built by WM-01** (pull request #914; this is what the later packages build on):

- **A route of the feature** is declared with `feature="work_management"` on its route; while the switch is off
  the app is built without it (`served_routes`, called in `create_app`, leaves out the routes of a switched-off
  feature), so the hub answers its path `404 not_found` like any path no route serves – there is no handler to
  reach.
- **An event kind of the feature** has no gate among these points: WM-01 gates routes and fields. The first
  package that adds a kind (WM-10, `filter.profile`) adds the gate in the hub's kind table
  (`src/agent_hub/log/events.py`) – a kind of a switched-off feature is refused with `kind_not_allowed`, item 2 –
  and every later package declares its kinds through it; each new kind is entered in
  `contracts/enums/event-kinds.json` and in the three kind tables (hub, runner, web client), package rule 15.
- **A field of a task** is an entry of the `TaskField` registry (discovered files `<area>/task_fields.py`). An
  entry names its check, its audit value, `notifies` and `topic_move`. `notifies` – whether a change of the field
  notifies the watchers – is declared from WM-01 on and read from WM-16a on; until then it has no effect.
  **`topic_move`:** when a request changes a task's topic, every registered field that has a `topic_move` function
  and that the request does not name takes that function's value – whatever the feature switch says, because it
  keeps the row valid (a sprint or a status of the old topic must not survive the move); the triggers of section 2
  item 9 are the same rule for writers that do not go through the registry.
- **A switched-off field** is refused with `400 request_invalid` at its pointer, and the answer carries
  `detail.reason: "feature_off"` (added by WM-02, the first package that brings such fields, in the registry's one
  refusal path), so that a client can tell "this hub has the feature off" from "this value is malformed". Without
  that, both read alike.
- **`task_reader`** is filled by `agent_hub/tasks/reader.py` from discovered files (`<area>/task_reader.py`).
- **The audit detail of `task.fields`** is a closed contract (`contracts/audit/task.fields.json`, today `status`,
  `urgency`, `assignee_id`, `topic_id` and `additionalProperties: false`): every package
  that adds a field adds its property there (and to `task.create.json` where the field can be set at creation),
  in its contract commit; an audit row with a property the contract does not name fails the hub's own check. The hub checks against
  `src/agent_hub/audit/detail_schemas.py`, the resolved form generated from `contracts/audit/`
  (`tests/platform/contracts/audit_details.py` compares the two): a package that adds or changes a detail
  contract regenerates that module in the same commit.
  **Every detail property this ADR names has its package:** `status_id`, `from_status_id`, `transition_id`,
  `resolution_id`, `system` and `reason` with the values `workflow_change` and `status_archived` (WM-02); the
  type, parent and colour properties (WM-03); `sprint_id`, `points` and the `reason` values `sprint_complete`,
  `sprint_archived` and `parent_sprint` (WM-07); the two dates (WM-09); the two estimates (WM-16b); `rule_run`
  (WM-14, also in `task.close.json`, `task.watch.json` and `task.offer.json`) and the value `rule` of `by` in
  the existing `task.close.json` (WM-14). The details of the other actions are contracts of
  their own, each added whole by its package: `task.rank` (the rank before and after), `task.key`, `task.watch`
  and `task.unwatch` (`source` and `user_id`, the watcher – the row's actor is whoever caused the row, so the
  watcher must be in the detail; WM-16a), `task.mention` (the mentioned `user_id`, one row per person; WM-16a),
  `task.worklog` and `task.worklog_void` (`log_id`, `seconds`, `remaining_before`, `remaining_after`; WM-16b),
  `task.offer` and `task.offer_answer`, `topic.keys_start` (`adopted`), `automation.disable` (`reason` with the
  values `status_gone` and `failing`; WM-14). **Every property of an audit detail is a scalar** – a string, a
  number, a boolean or null –, never a list or an object: the readers of the base drop a row whose detail holds
  anything else (`audit_row` of `src/agent_platform/inbox.py`, line 236, and the web's `isAuditRow`). So
  `task.rank` has two scalar properties, `task.key` the topic and the number, `task.mention` one row per
  mentioned person, and `task.offer` and `task.offer_answer` the offer's ID and the answer's code. Further
  property names are the owning package's (package rule 16).
- **Web:** a route of the feature carries the handle `WORK_ROUTE` and shows the not-found page while the switch
  is off; a navigation entry of the feature is a `NavEntry` with `hidden` computed from the switch.
- **The agent tool reads the switch like the web client.** `GET /v1/config` is a route of the class `anon`, which
  an active agent key passes (`BROWSER_ADMITTED` and `agent_allowed` in `src/agent_hub/agents/scope.py`), the hub
  signs its answer to a signed request, and the relay forwards every `GET` of a session (`relay_allowed` in
  `src/agent_runner/orchestrator/scope.py`). So a command of the feature reads `features.work_management` from
  its signed `GET /v1/config` once per command run (`agent_platform/work.py`): off, or an older hub whose answer
  has no `features`, ends the command with the refusal "work management is switched off on this hub"
  (`work_management_off`) before any request to a route of the feature; on, a `404` of such a route means what it
  means everywhere – not found or not readable –, never "switched off". The tool guesses nothing from a `404` and
  reads no object first. (An API path no route serves: on `develop` a `GET` or `HEAD` of such a path answers `404` without a
  query and `400` with one – it is matched by the catch-all `not_found_page` of
  `src/agent_hub/static_routes.py` (line 176, registered last by `collect_routes` of `app.py`, line 59; the
  router registers `HEAD` with every `GET`, `src/agent_hub/http/routing.py`, line 168), which declares no query
  names, so `check_query` (`src/agent_hub/http/pipeline.py`, lines 145–151) refuses any query with `400
  request_invalid` and, without one, the route itself raises `not_found`. A `POST`, `PUT`, `PATCH` or `DELETE`
  of such a path matches no route (`match_route` takes a full match of path and method only), so `check_query`
  judges nothing and the answer is `404 not_found` whatever the query (the router's `405` is answered as `404`
  by `http_error` of `src/agent_hub/http/handlers.py`); a WebSocket upgrade to it is closed with code 1008. WM-01
  (pull request #914) makes the `GET` and `HEAD` answer `404` whatever the query and states the rule in
  03-api.md §1.) Every command on an organization's route names its organization, as the
  tool's commands do today (`src/agent_platform/customfields.py:1039`).
- **Either order of the two pull requests.** This text describes the first package as pull request #914 builds
  it. Whichever of #914 and this design reaches `develop` first, the other follows it: the "planned" marks of the
  first package's sections are turned to built by that package's own pull request when the design is already on
  `develop`, and otherwise by one follow-up pull request of its task once it is (package rule 10).

**Audit actions of this ADR – one list** (each write route of 03-api.md §4.18 names its action there; the contract
of each is `contracts/audit/<action>.json`, added by the package of the route): `task.fields`, `task.create`,
`task.rank`, `task.key`, `task.watch`, `task.unwatch`, `task.mention`, `task.worklog`, `task.worklog_void`,
`task.offer`, `task.offer_answer` (on tasks); `workflow.put`, `workflow.archive`, `workflow.unarchive`,
`resolution.put`, `resolution.archive`, `resolution.unarchive`, `topic.workflow`, `issue_type.put`,
`issue_type.archive`, `issue_type.unarchive`, `topic.types`, `topic.keys_start`, `board.put`, `board.archive`,
`board.unarchive`, `sprint.create`, `sprint.edit`, `sprint.start`, `sprint.complete`, `sprint.archive`,
`sprint.unarchive`, `automation.put`, `automation.enable`, `automation.disable`, `automation.archive`,
`automation.unarchive` (configuration and planning). **The read log of the new `GET` routes** (every
authenticated `GET` declares a `read_resource` and writes `read.<resource>`, 03-api.md §1 and
`src/agent_hub/http/routing.py`; one row per request with the target and an empty detail, also for a route that
answers many tasks, as `read.workgroup.tasks` does it): `read.org.workflows`, `read.org.workflow`,
`read.org.resolutions`, `read.org.topics.work`, `read.org.topic.work`, `read.task.transitions` (WM-02);
`read.org.issue_types`, `read.org.topic.types`, `read.org.topic.key` (WM-03); `read.org.topic.boards`,
`read.org.board`, `read.org.board.view`, `read.org.board.column.cards`, `read.org.board.lanes` (WM-05); `read.org.board.sprints`,
`read.org.sprint`, `read.org.sprint.health`, `read.org.board.backlog`, `read.org.board.backlog.tasks` (WM-07);
`read.org.topic.timeline` (WM-09); `read.org.sprint.report`, `read.org.board.reports.velocity`,
`read.org.topic.reports.flow`, `read.org.topic.reports.created_resolved` (WM-12); `read.org.automation.rules`,
`read.org.automation.rule.runs`, `read.org.automation.runs`, `read.task.automation_runs` (WM-14);
`read.task.watchers` (WM-16a); `read.task.worklogs` (WM-16b) – thirty, one per new `GET` route of 03-api.md
§4.18, which names each beside its route. **By rule, for every action of this list:** its package adds the
action to `contracts/enums/audit-actions.json` and its detail contract `contracts/audit/<action>.json` (a
`read.*` contract is the base's empty detail, `common.json#/$defs/empty`) and regenerates
`src/agent_hub/audit/detail_schemas.py`; the "Contracts" lists of the sections name the write actions and do not
repeat the read actions. **Existing actions a new function writes through an
existing code path** – no new action, each named where it arises: `task.close` and `session.stopping` /
`session.stopped` when a change into a `completed` status closes a task (by a person as today; by a rule with
`by: "rule"` and `rule_run`, section 8 item 6); `task.fields` for a topic move, an assignment and a reopening, as
today. The settings of a person (`theme`, `shortcuts`,
`work_notifications`) are audited by the existing action of `PUT /v1/me/settings`, `settings.put`. A sealed profile
(`workflow.profile` and the others) is an event and audited as every event is.

**Alternatives.** *An environment variable per host:* not versioned, set by hand per environment, and invisible in a
review. *A switch per organization at the hub:* a second mechanism beside the one the repository has; an early
access for one organization can be added later as a key of the same file. *Shipping the tables only with the switch:*
a migration cannot depend on an environment (ADR-504). *Filling ranks, status times and projections only when the
switch turns:* a data step at the moment of switching, on the largest environment last and least tested; maintained
from the migration on, the step has run in DEV and STG long before.

## 12. Reused and added

**Reused** (existing elements). Every `file:line` of this section – and of every other place in this ADR that names
a line – is the place at one commit of `develop`, `64154271` (2026-12-10), checked against it; lines move, so each
is named with its function or route, which is what a later reader looks for:

| Element | Place | Reused for |
|---|---|---|
| `PUT /v1/tasks/{task}/fields` and its checks | `src/agent_hub/tasks/routes.py:242` (`put_fields`, the route), `src/agent_hub/tasks/fields.py:147` (`def put_fields`) and `:101` (`def update`) | every write of a hub field of a task: `status_id` with the transition checks, type, parent, colour, sprint, points, dates, estimates, the position `rank` of one task, a move to another topic; bulk edit, sprint planning and a drop on a board are requests of this route; there is no transition route, no sprint-tasks route and no bulk route |
| the task list of a workgroup | `src/agent_hub/tasks/routes.py:295` (`def list_tasks`, `GET /v1/workgroups/{wg}/tasks`, contract `workgroup-tasks.request.json`) | the search of the query language (`where`), the new plain filters and the new values of `order`, as the two tables of 03-api.md §4.18 list them (the row of the task list and "The values of `order`"); no search route |
| task counts | `src/agent_hub/tasks/routes.py:368` (`task_counts`, `GET /v1/orgs/{org}/tasks/counts`, contract `orgs-tasks-counts.*`) and `:443` (`task_counts_across`, `GET /v1/me/tasks/counts`, contract `me-tasks-counts.*`) | the count of a query (`where`) and its groups (`group_by`); `by_status` stays the count per category; no count route |
| task links | `src/agent_hub/tasks/routes.py:251` (`post_link`, the route), `src/agent_hub/tasks/links.py:104` (`def create`) | the dependencies of the timeline, `linkedTasks()` |
| user settings | `src/agent_hub/me/routes.py:369` (`put_user_settings`, `PUT /v1/me/settings`, contract `me-settings-put.*`) | `theme`, `shortcuts`, `work_notifications` |
| the configuration route | `src/agent_hub/config_api/routes.py:33` (`get_config`, `GET /v1/config`) | `features` |
| the close of a completed task | `src/agent_hub/tasks/fields.py:124`–`130` (in `def update`: `close_task`, `stop_sessions`, the audit row `task.close`) | a change into a `completed` status, by a person or by a rule's action, closes the task through this path and no second one (section 8 item 6) |
| the audit chain's actor kinds | `src/agent_hub/audit/chain.py:54` (`ACTOR_KINDS`), `:56` (`AGENT_ACTORS`), `:193` (in `def validate_row`, line 185: the check that admits `on_behalf_of` only for the kinds of `AGENT_ACTORS`) | the actor kind `automation` of a rule's audit rows, acting on behalf of its author, is one more entry of the two sets; no second way to record an actor |
| the closed audit detail contracts | `contracts/audit/` (`task.fields.json`, `task.create.json`, `task.close.json`) with their generated form `src/agent_hub/audit/detail_schemas.py` | every new detail property is added to these contracts (section 11) |
| the read log | `src/agent_hub/http/routing.py:117`–`123` (in `make_spec`: an authenticated `GET` declares a `read_resource`, and `read.<resource>` is an audit action) | every new `GET` route writes its `read.<resource>` row by this one mechanism (section 11, the read log of the new `GET` routes) |
| the saved view | `contracts/events/objects.json` (`view_column`, `view_group_by`, `view_group_key`, `body_view_profile`), read by `parseView` of `web/src/core/tasks/views.ts:285`, checked by `viewBodyProblem` of `web/src/core/tasks/viewcheck.ts:188` and `body_problem` of `src/agent_platform/viewcheck.py:187` | the new columns and groups of a view are new values of the existing contract, no second kind (section 6 item 6) |
| the audit page's word for an actor | `web/src/ui/screens/audit/AuditView.tsx:361` (in `function Row`, line 355: the catalog key `audit.actor.<kind>`) | the word for a rule is the new key `audit.actor.automation`; the row is not drawn a second way |
| the agent tool's history of a task | `src/agent_platform/taskhistory.py:56` (the tuple `AGENT_ACTORS`, read in the method `audit_actor`, line 134: the person of a row is its `on_behalf_of` for these kinds) | the entry of a rule's row keeps the shape an agent's row has: `actor` is the name of the person of `on_behalf_of`, here the rule's author; a branch of its own keeps `by_agent` false and identifies the rule and the run (section 8 item 6) |
| the environment rule | `src/agent_runner/github/approval_policy.py:285` (`def environment_of`; its docstring ends at line 288) | its twin in the hub, one vector list |
| the extension points of the first package (WM-01, pull request #914; not on `develop` at the commit named above, so named without lines) | the route declaration `feature=`, the `TaskField` registry (`<area>/task_fields.py`), `agent_hub/tasks/reader.py` (`task_reader`), the web route handle `WORK_ROUTE` and `NavEntry.hidden`, `agent_platform/work.py` (`work_management_off`) | every later package declares its routes, fields, reader parts, web routes and navigation entries through them and adds no second mechanism (section 11, "The extension points as built by WM-01") |
| the task row of a list and the card of the situation board | `web/src/ui/screens/tasks/TaskItem.tsx:301` (`TaskItem`), `:323` (`BoardCard`), `:355` (`TaskBoardCard`) | the row of the backlog, the timeline and every full list is `TaskItem`, the card of the status board is `TaskBoardCard`, each extended by the parts a ticket shows (key, type icon, priority, avatar, labels, epic badge, points, lozenge, progress); no second row and no second card |
| the windowed list | `web/src/ui/lists/WindowedList.tsx:169` | every full list and every column sub-page |
| the throttle of a re-read after frames and the reload on a round of the live channel | `web/src/core/attention/load.ts:171` (`function throttled`, with `SUMMARY_MS` of line 47: at most one load per window and key, a call inside the window answered by one load at its end; used by `refreshSummary`, line 188), `web/src/ui/hooks/useLiveReload.ts:9` (`useLiveReload`) | the re-read of a page's readers after frames of tasks it shows runs through this helper with this window – WM-06 exports it from its module and adds no second throttle – and a page reads its list and readers again on every round through `useLiveReload` (Context, "Per-reader figures") |
| calm building blocks | `web/src/ui/calm/Overview.tsx:52`, `FullListPage.tsx:109`, `FilterBar.tsx:80`, `Disclosure.tsx:94`, `StateLabel.tsx:15`, `TimeLabel.tsx:37`, `NameWithId.tsx:26`, `ResponsiveTable.tsx:66`, `ActionGroup.tsx:47` | every new page; the lozenge extends `StateLabel` |
| the capture form | `web/src/ui/screens/tasks/CaptureForm.tsx:38` | "Create" from everywhere |
| task page parts | `web/src/ui/screens/task/TaskFields.tsx:85`, `TaskCustomFields.tsx:282`, `TaskLinks.tsx:341` | the detail column and the content column |
| the table, the filters, the views bar, the status mark | `web/src/ui/screens/tasks/TableView.tsx:968`, `TicketFilters.tsx:64`, `ViewsBar.tsx:66`, `StatusMark.tsx:74` | bulk edit, the query switch, saved filters, the agent's state beside the lozenge |
| the sheet and the picker | `web/src/ui/responsive/Sheet.tsx:16`, `web/src/ui/lists/Picker.tsx:29` | dialogs on a phone, the parent, sprint and mention pickers, the command palette |
| the shell | `web/src/ui/shell/Nav.tsx:72` (`Nav`), `CategoryNav.tsx:13` (`CategoryNav`), `Header.tsx:41` (`Header`), `icons.tsx:37` (`ShellIcon`) | the tree, the page bar, the header items, the icon pattern |
| charts | `web/src/ui/charts/RangeSwitch.tsx:8` and the uPlot wrapper beside it | the report charts |
| the agent tool's ticket commands | `def register` of `src/agent_platform/taskviews.py:939`, `tasklinks.py:164`, `taskimport.py:798`, `taskhistory.py:343`, `customfields.py:1027` | the pattern and the shared helpers of the new commands; `task import` gains the new columns |

**New beside an existing element** (the deviation REVIEW.md asks for: the element and its different job):

| New | Existing element | Its different job |
|---|---|---|
| `POST /v1/tasks/rank` | `PUT /v1/tasks/{task}/fields`, `src/agent_hub/tasks/routes.py:242` | the fields route sets values of one task; the rank route sets nothing but the order of 1–100 tasks relative to an anchor, in one transaction |
| `GET /v1/tasks/{task}/transitions` | `GET /v1/tasks/{task}` (the task row) | the row says where a task is; this read says where it may go now and what blocks each way for the caller, computed by the hub |
| `GET /v1/orgs/{org}/boards/{board}/view`, `…/columns/{column}/cards`, `…/backlog`, `…/backlog/tasks`, `GET /v1/orgs/{org}/topics/{topic}/timeline` | `GET /v1/workgroups/{wg}/tasks`, `src/agent_hub/tasks/routes.py:295` | the list pages the tasks of one workgroup in one order; these answer, for one topic over the readable workgroups, columns, sprints or epics with their counts, limits, sums, spans and first ten rows, which a client could only compute itself from every page of every workgroup (E-58) |
| `GET /v1/orgs/{org}/boards/{board}/lanes` | `GET /v1/orgs/{org}/tasks/counts` with `group_by`, `src/agent_hub/tasks/routes.py:368` | the counts route groups the tasks a `where` selects; the lanes are the groups of the cards of one board – the statuses its columns map, its sprint choice, its completed window –, which no `where` of a client states, in the order and with the keys of the board view |
| `GET /v1/orgs/{org}/resolutions` and its `PUT`, archive and unarchive | the statuses of a workflow (`PUT …/workflows/{workflow}`) | a status belongs to one workflow; a resolution is one list of the organization that every workflow offers, so it has its own small routes |
| `GET /v1/orgs/{org}/topics/work`, `GET /v1/orgs/{org}/topics/{topic}/work` | `GET /v1/scopes/{org}/events?kinds=topic.profile` (the only read of topics today) | the events answer sealed names of topics the hub cannot read; this answers what the hub itself holds about a topic in IDs and codes (workflow, pending change, keys started), which no event carries, and – as the one source of the projects pages – the list of the organization's topics with the caller's number of open tasks of each, which a client could only count from every task list |
| `task_reader` beside the rows | `task_row`, `contracts/api/objects.json` | the row is one object for every reader and is sent as a frame; the reader object holds what differs per caller and is never sent as a frame |
| `PUT`, `DELETE /v1/tasks/{task}/watch` and the watcher routes | the pin of a task, `hub.task_pin` (ADR-715) | a pin orders the start tree for one person; a watcher is notified of changes |
| `POST /v1/tasks/{task}/mentions` | `POST /v1/events` (the event that holds the text) | the event is sealed; this names to the hub, in IDs, whom the sealed text mentions |
| the work-log routes | – | no existing element records time |
| the report routes | `GET /v1/orgs/{org}/audit` | the audit lists rows a member reads; a report is a series the hub computes from the projections |
| the notification kinds of section 9 | `task.reply`, `task.attention` and the other kinds of `hub.notification` | those tell of an agent's state or a reply; the new ones of a person's change of a ticket |
| the saved filter `filter.profile` | the saved view `view.profile` (ADR-455 §6) | a view holds the simple filters, columns, groups and mode in a closed schema; it gains only the values of the new columns and groups (section 6 item 6 says what each client from before does with such a view: none writes it over; the older web client applies it without them, the older agent tool does not list a version with a new column), and a filter holds a query text, which a view must not (section 6, Alternatives) |
| "Create" in the header and the status lozenge | `CaptureForm` and `StateLabel` | none: both are the existing elements, extended |

**Added** (nothing existing does the job) – the complete list by kind:

- **tables and columns:** those of 02-data-model.md §2.4.6 (the list "Storage of every table" of the Context names
  every table), with the six triggers `task_status_sync`, `task_key_assign`, `task_subtask_topic`,
  `task_sprint_topic`, `task_rank_assign`, `task_tree_workgroup`; the history triggers `task_history_<area>` on
  `task` and `<table>_history` on each of the eleven new `HISTORY` tables – `workflow_history`,
  `workflow_status_history`, `workflow_transition_history`, `resolution_history`, `topic_workflow_history`,
  `issue_type_history`, `topic_type_history`, `board_history`, `board_column_history`, `sprint_history`,
  `automation_rule_history`; the append-only protection of `automation_run` and `task_mention`, in the form
  02-data-model.md §1 defines for an [AO] table – principle 2: the trigger `hub.refuse_change()` `BEFORE UPDATE
  OR DELETE` for each row and `BEFORE TRUNCATE` for each statement, `ENABLE ALWAYS`; principle 4: the writer gets
  only `SELECT, INSERT`;
  the two projections `work_status_change` and `work_sprint_change`, and the three jobs `work.workflow_change`,
  `work.automation`, `work.due`;
- **routes:** the new routes of 03-api.md §4.18 and the new fields and parameters of the existing ones named
  there; the objects `task_reader`, `topic_work`, `sprint_health`; `features` in the answer of `GET /v1/config`;
- **event kinds (ten):** `workflow.profile`, `resolution.profile`, `type.profile`, `topic.work`, `board.profile`,
  `sprint.profile`, `filter.profile`, `dashboard.profile`, `automation.profile` (org scope) and `task.worklog`
  (workgroup scope);
- **error codes:** `transition_not_allowed`, `condition_failed`, `hierarchy_invalid`; the quota scopes `workflow`,
  `board`, `sprint`, `automation` of `413 quota_exceeded`; the parser's codes of `contracts/query/errors.json`
  (section 6);
- **notification kinds (eight):** `task.assigned`, `task.status`, `task.changed`, `task.mentioned`, `task.due`,
  `task.agent_offer`, `automation.notice`, `sprint.state`, with the setting `work_notifications`; the settings
  `theme` and `shortcuts`;
- **audit actions:** the list "Audit actions of this ADR" of section 11, each with its contract
  `contracts/audit/<action>.json`; the actor kind `automation`; the properties added to the existing detail
  contracts `task.fields.json`, `task.create.json` and `task.close.json` (section 11);
- **contracts:** the files each section names under "Contracts"; the query grammar, its field files, the value
  kinds `contracts/query/kinds.json` and the vectors of `contracts/vectors/query/`, `rank/` and `environment/`;
  the view types `work.projects`, `work.settings`, `work.board`, `work.backlog`, `work.timeline`, `work.reports`,
  `work.automation`, `work.dashboard` of `contracts/enums/ui-views.json`;
- **hub code:** `src/agent_hub/features.json` with `agent_hub.features`, and `src/agent_hub/work/`;
- **web client:** the screens of section 10, `web/src/ui/work/` (lozenge, icons, avatar, key link, progress, drag
  and drop – the parts the existing row `TaskItem` and card `TaskBoardCard` are extended with, not a row or card
  of their own), `web/src/core/work/`, `web/src/core/query/`, `web/src/core/shortcuts/`;
- **agent tool:** the command groups `workflow`, `resolution`, `type`, `board`, `sprint`, `backlog`, `timeline`,
  `report`, `dashboard`, `automation`; the new commands of existing groups – `topic workflow set`, `topic work`,
  `topic types`, `topic key set`, the new `task` commands, `settings set --theme` and `--shortcuts`,
  `notifications settings` – (the one table: agent-parity.md, "Routes and commands"); `src/agent_platform/work.py`
  and `src/agent_platform/query/`.

A drag-and-drop
library (`@dnd-kit/core`, `@dnd-kit/sortable`, MIT) is the one new web dependency, loaded only by the route chunks
of the board, the backlog and the timeline (decision note of WM-06).

## 13. Open decisions of the owner

| ID | Question | Recommendation |
|---|---|---|
| D-906-1 | The word for a topic in the user interface: "Thema / Topic" as today, or "Projekt / Project" as a Jira user expects it? One term for one thing (C10). | "Projekt / Project" everywhere, in one change; the data name `topic` stays. Until decided the catalogs keep "Thema / Topic", also for the new navigation entry and pages (§10 item 1, "The word"); addresses and code are neutral, so either answer is a change of catalog entries only. |
| D-906-2 | Who configures workflows, types, keys, boards and rules: admins of the organization only, or every member (as topics, fields and labels today)? | Admins only; planning (sprints, rank, fields of a task) stays with every member who may write the tasks. |
| D-906-3 | A panel gadget of a dashboard shows rows or a chart whose one place is elsewhere: the first ten rows of a saved filter (its place: the task overview with that filter), a pie chart by a field (the same), the chart of a report (the report's page), sprint health (the summary of the sprint's board). The order names these gadgets ("filter results, pie chart by field, sprint health, assigned to me"); E-61 and ADR-642 §1 want every view at one place. (a) The panel is the overview level of that place and links to it – its beginning or its figures, never a second full presentation (§7 item 3, §10 item 12) –, or (b) a gadget is only a figure with a link? | (a), and the design is built so: it is what a dashboard is for, and every full list, chart page and board keeps its one place. With (b) the four panel types become figure gadgets with links and the panels are dropped. |
| D-906-4 | Dark mode for the whole web client as part of this work (WM-04), or the new pages only? | The whole client: one look, one switch. |
| D-906-5 | A board column shows its first ten cards on the landing page (C3). Is that the reading of E-70 the owner wants for a board? | Yes; the alternative is an explicit exception of the owner for work surfaces, which this design does not assume. |
| D-906-6 | Rule [E-76](../KONZEPT.md#e-76) was entered from the task order of 2026-12-10, which was written in English and given through the owner's agent. Does the owner confirm the entry as a rule of the owner? | Confirm. If the owner declines, the entry and its requirement row are removed and this ADR cites E-41 alone. |
| D-906-7 | A rule acts with the rights of the admin who last saved it and changes nothing in a workgroup that admin may not write (§8 item 6). Should a rule of the organization instead act in every workgroup, as the platform? | No: keep the author's rights; an organization that wants a rule everywhere has it saved by an admin who writes everywhere. |
| D-906-8 | A tree – a parent, its children and their epic – lives in one workgroup (Context, rule 3; §2 item 3): a parent must be a task of the child's workgroup (a task's workgroup never changes, so a tree stays where it was made). The cost: an epic and all its stories and sub-tasks are planned in one workgroup; work of one epic that is done in several workgroups needs an epic per workgroup (a topic, a board, a sprint and the timeline still span workgroups, and an epic may hold stories of other topics). The alternative: trees across workgroups, with a view of every tree per reader (progress, sums and swimlanes over the children each reader reads) and recorded exceptions – the opaque ID of a parent or epic a reader cannot read, a refusal that tells of an unreadable open child or sub-task, a type change judged over unreadable children. Is one workgroup per tree accepted? | One workgroup per tree. It is what lets every reader of a task read its parent, epic and children, so that no figure differs per reader and nothing of a hierarchy reveals a task; the alternative was drafted and needed four recorded exceptions and a per-reader object for every tree. |
| D-906-9 | A rule names no task, and no transition condition looks at the tasks that block a task (§8 items 3 and 4; §1 item 7): a rule's condition may not use `parent`, `epic`, `key`, `childrenOf()` or `linkedTasks()` (only `parent IS [NOT] EMPTY`), its action `set_field` cannot set a parent, a run records no task but its own, and the catalog of conditions has no `blockers_completed`. The cost: no rule "for the children of epic X" (a label or a sprint serves instead), no rule that moves a task under a parent, and a workflow cannot hold a task until its blockers are done (the timeline marks a late dependency). The alternative: allow them, with the parts of a rule that name a task answered only to members who read that task, and with a recorded exception for the refusal that tells of an open blocker in a workgroup the caller cannot read. Is this accepted? | As designed: every member reads the rules, so a rule must carry no trace of a task, and a link may lead into a workgroup the caller cannot read. Both can be added later without a change of stored data. |
| D-906-10 | The hub's own close paths – `POST /v1/tasks/{task}/close`, a task booked as done by its agent (`task.complete`) or by the system when its pull requests ended – move a task to the default `completed` status (§1 item 10). In a topic with an own workflow: (a) they complete the task without the workflow's conditions (`resolution_required`, `assignee_required` and the others), as today, or (b) they are refused while a condition of the transition to the default `completed` status fails? | (a), as today and as designed: these paths exist (ADR-107, ADR-387) and follow facts that have happened; (b) would change the behaviour of every task with an agent in such a topic – a close could be refused and an agent could no longer book its task as done. |
| D-906-11 | The owner rule of 2026-12-10 (CONTRIBUTING.md, "The frontend shows what the database holds") lets the client compute no figure, total, count or state of its own and asks that a case which only a change of what is stored sealed could fix is named for the owner. This design has five such cases; in each the value the client works on is sealed, so the hub can neither filter, sort, group nor count by it: (1) **the bounded scan** – a query with a client rest, the parent picker and the title search of the header filter opened sealed values (titles, descriptions, labels, custom fields, repositories) and show the count "searched {n} tasks", as the task overview does on the base (06-web.md §5.1a, "Bounded search"; ADR-086); a `filter_results` panel of such a filter shows the same line; (2) **a sort or a search by a sealed value** – tasks over the scanned rows by the sealed values of the columns `title`, `github_org`, `github_repo`, `labels` and a custom field and by the sealed names of the columns `assignee`, `topic`, `workgroup`, parent and sprint (§6 item 5; a query's `ORDER BY` a sealed field alike), and a configuration list by the sealed name of its objects: over the whole list where the route answers it whole, else over the loaded rows with "load all" and their count (ADR-455 §5); (3) **the `pie` panel grouped by a sealed field** (a label, a custom field), which counts the opened values of the scanned tasks (§7 item 3); (4) **the grouped table's count of a group by a label or a custom field**, and of every group while a filter or search over a sealed value is active, over the loaded rows (ADR-455 §5a; §6 item 6); (5) **the number of a person's dashboards**, on the dashboards page and against the bound of 50: a dashboard is a sealed event whose `deleted` mark is in its body (§7, Bounds). Not among them, because the hub holds the value and answers it: a sort of tasks by a hub field (the task list's `order`), the count of a group by a hub field (the `group_by` of the counts route the page uses, for any choice of organizations and workgroups) – except while a filter or search over a sealed value is active, case 4 –, the number and the list of projects (the list of the topics' configuration) and the number of a part of a list (live, hidden, archived, planned). Only storing a title, a label, a custom field, an object's name or a dashboard's `deleted` mark, or a key of it, in plaintext would let the hub do these five. (a) Keep the five as designed; (b) show no number of the client and offer no client sort: the scan without its count, no sort or search by a sealed value, no pie by a sealed field, no count on such a group, no number of dashboards; (c) store the values in plaintext so that the hub filters, sorts and counts. | (a): each number says how far the client searched or how many sealed objects it opened and never stands for a figure of the hub – a query with a client rest cannot be a figure gadget (§7 item 3) –, and the base has the first, the second and the fourth of them today. (c) weakens the encryption design, which the rule itself excludes. Every other number and state of this design is a field of a hub answer (Context; §10 item 11). |

## Consequences

- A person who knows Jira finds projects, boards, a backlog, sprints, a timeline, reports, dashboards, filters and
  automation at the places and under the names they expect; an agent reaches each through `agent-platform`.
- The hub learns the structure of the work – which status ID, type, parent, sprint, rank, dates, points and time a
  task has, who watches it, and the rules in codes – and no name or text. 04-crypto.md §7 gains these rows.
- Existing tasks, views, imports and clients keep working: a task without a topic or in a topic without an own
  workflow behaves exactly as today.
- A known limit for clients older than WM-25 (section 6 item 6): a saved view that was given a new column, a new
  group or a sort by a new column afterwards is never written over by such a client; the older web client shows it
  without those parts, and the older agent tool does not list that version of it (the previous fitting version,
  marked locked, or nothing for a view first saved so). Views saved before, and views without a new value, are
  untouched; updating the tool ends it. The base has no way to tell an older tool that a stored body is newer than
  it, and this design adds none.
- The audit rows carry the reports; the projections are rebuilt from them, also for the past.
- Order of the rollout: the hub with the switch off, then the clients; DEV runs everything switched on; STG and
  production follow by the switch.

## Specification and evidence

- 02-data-model.md §2.4.6, 03-api.md §4.18, 04-crypto.md §4.3 and §7, 06-web.md §2.4, §5.7 and §12, 07-testing.md
  §2.6, 10-work-packages.md §9, [agent-parity.md](../agent-parity.md) "Work management",
  [work-management-work-packages.md](../work-management-work-packages.md) (packages, database changes, tests,
  design acceptance).
- Evidence per package: hub tests with a real PostgreSQL, contract tests, web unit tests, end-to-end tests on desktop
  and phone, agent tool tests; the eight acceptance flows of E-76 as end-to-end tests (WM-26).

## Deviation from DESIGN.md

None beyond ADR-001.
