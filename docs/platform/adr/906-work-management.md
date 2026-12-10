# ADR-906: Work management – workflows, issue types, keys, rank and boards, sprints, timeline, a query language, reports, automation, watchers and time logging on top of the captured tasks

Status: Accepted (2026-12-10) as the design of rule E-74. Specified, not built: the work packages WM-01 … WM-26
([work-management-work-packages.md](../work-management-work-packages.md)) build it behind the feature switch of
section 11; until a package is merged the built state of the documents it names holds. Extends
[ADR-107](107-captured-tasks.md), [ADR-108](108-task-dashboard.md) and [ADR-455](455-jira-like-tickets.md); nothing of
them is superseded. The open decisions of the owner are listed in section 13.

- [KONZEPT](../KONZEPT.md): [E-74](../KONZEPT.md#e-74), [E-41](../KONZEPT.md#e-41), [A22](../KONZEPT.md#a-22), [E-04](../KONZEPT.md#e-04), [E-26](../KONZEPT.md#e-26), [E-50](../KONZEPT.md#e-50), [E-58](../KONZEPT.md#e-58), [E-61](../KONZEPT.md#e-61), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67), [E-70](../KONZEPT.md#e-70)
- Deviates from DESIGN.md: no
- Summary: The captured tasks become a complete work management that a person who knows Jira finds their way around at once: workflows with statuses in three categories and transitions, issue types with a hierarchy and keys per topic, a rank, status boards with drag and drop, sprints and a backlog, start and due dates with a timeline, a query language, reports and dashboards, automation rules, watchers, notifications and time logging. The hub holds IDs, codes, numbers and times and computes every figure; every name and text stays sealed; nothing is deleted; old clients keep working; everything ships behind one feature switch per environment

One pull request adds one ADR number ([README.md](README.md)), so the eleven decisions of this design are the sections
1 to 11 of this one ADR, each with its own context, decision, zero-knowledge table, contracts, rights, bounds, routes,
commands and alternatives. Other documents cite them as "ADR-906 §n".

## Context

The owner ordered ([E-74](../KONZEPT.md#e-74)) that anyone who knows Jira finds their way around agent.dfx.swiss at
once: the same concepts, the same places, the same flows, with an agent that can execute any ticket as the extra. The
order names six parts: a status board with drag and drop; custom statuses and workflows; issue types with a hierarchy
and keys; a backlog and sprints; a timeline; and a query language, reports, dashboards, automation, watchers, time
logging, bulk edit, quick create, keyboard shortcuts and parity of the agent tool.

What exists and is reused (the list with file and line is section 12): captured tasks with `status`, `urgency`,
`assignee_id` and `topic_id` at the hub and `PUT /v1/tasks/{task}/fields` (ADR-107); topics as sealed `topic.profile`;
custom fields, labels, links (`relates`, `blocks`, `duplicates`), the table, grouping, saved views, the history from
audit rows and signed events, and the bulk import (ADR-455); the dashboard with list, table and the board of the agent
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
- **The hub does not delete** ([E-66](../KONZEPT.md#e-66)): a status, workflow, type, board, column, sprint, rule,
  watcher or work log is archived, ended or voided by a time column and stays stored and readable in the history; no
  route of this ADR removes a row. A table of this ADR whose rows a route updates (a position, a limit, a rule's
  structure) gets the trigger `<table>_history` of 02-data-model.md §2.10, so the overwritten values are kept in
  `hub.row_history`, and its entry in `agent_hub.storage.history`.
- **Nothing twice** ([E-67](../KONZEPT.md#e-67)): the figures of the reports are projections of the audit rows the hub
  already keeps, rebuildable from them, not a second log.
- **Additive contracts**: every new field, route, kind, code and table is additive. An older client never asks for the
  new routes and kinds and keeps reading `status` as `todo`, `inProgress` or `completed`; an older hub answers the new
  routes `404` and refuses the new kinds (`kind_not_allowed`), and the clients then say that the hub does not support
  it.
- **Bounds** (ADR-086): every list is paged with the hub's `LIST_MAX`, every configuration object has a maximum, and a
  scan over sealed values is the bounded scan with its count of searched tasks.
- **Parity** ([E-04](../KONZEPT.md#e-04), [E-26](../KONZEPT.md#e-26)): every function has a command of `agent-platform`
  and so reaches the MCP `run`.

Terms: a **topic** is what Jira calls a project (the user interface term is decision D-906-1). The **category** of a
status is one of the three existing status codes `todo`, `inProgress`, `completed`. The **work-management switch** is
the feature switch of section 11; while it is off the hub answers every route of this ADR `404 not_found` and refuses
the new fields of existing routes with `400 request_invalid`.

Rights used below: `org:member`, `org:admin`, `wg:read`, `task:read`, `task:write` as in 03-api.md §3. **Configuration**
(workflows, issue types, the key of a topic, boards, automation rules) needs `org:admin` (decision D-906-2);
**planning** (sprints, rank, the fields of a task) needs `org:member` and `task:write` on the tasks it changes.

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
   - `workflow_status` (`id`, `workflow_id`, `org_id`, `category`, `position`, `initial`, `category_default`,
     `archived_at`): exactly one live status is `initial`; in each category that has a live status exactly one is
     `category_default`; a workflow has at least one live status in each of the three categories;
   - `workflow_transition` (`id`, `workflow_id`, `from_status_id` NULL = from every status, `to_status_id`,
     `conditions`, `position`, `archived_at`): one live transition per pair;
   - `workflow_resolution` (`id`, `workflow_id`, `position`, `is_default`, `archived_at`);
   - `topic_workflow` (`topic_id`, `org_id`, `workflow_id` NULL, `change_pending`, `updated_by`, `updated_at`): the
     workflow of a topic, and `workflow_change` (`id`, `org_id`, `topic_id`, `from_workflow_id`, `to_workflow_id`,
     `mapping`, `requested_by`, `requested_at`, `moved`, `done_at`): every change of it (item 13);
   - `task.status_id` NULL → `workflow_status`, `task.resolution_id` NULL → `workflow_resolution`, `task.status_at`.
3. **The default workflow is built in and has no rows.** A topic without `topic_workflow.workflow_id`, and every task
   without a topic, uses it: the three statuses are the three categories (`status_id` NULL), every transition is
   allowed, there is no condition and one built-in resolution "Done" (`resolution_id` NULL). Their names come from the
   message catalogs as today (Offen / In Arbeit / Erledigt). **Existing tasks migrate without a data change:** every
   existing row has `status_id` NULL and keeps its `status`.
4. **`status_id` NULL means the default status of the category.** In a topic with an own workflow a task whose
   `status_id` is NULL stands in the workflow's `category_default` status of its `status`. So code that writes only
   `status` – the previous hub release during a rollout, the trigger, an older client – always leaves a valid state:
   the trigger `task_status_sync` sets `status_id` to NULL whenever `status` changes in a statement that does not
   set a `status_id` of the same category, and refuses a `status_id` whose category differs from `status`.
5. **Sealed names**: org-scope event kind **`workflow.profile`** (header `ref` = the workflow ID, `wg` and `task`
   empty, author a user, right org admin, `device_pull: false`), body `{name, statuses: {<status id>: <name>},
   transitions: {<transition id>: <name>}, resolutions: {<resolution id>: <name>}}`; names 1–60 characters on one
   line, unique per kind within the workflow by the rule of case of ADR-455 §2. The newest verified event of a `ref`
   wins; a body is used only when it is read completely. A status the newest profile does not name shows as "Status
   without a name" with its category colour, never as an ID.
6. **Transitions are enforced by the hub**, in the transaction that changes the status, under the row lock of the
   task. `POST /v1/tasks/{task}/transition` `{to_status_id | to_category, transition_id?, resolution_id?, rank?}`
   (`task:write`) answers `{task}`. Refusals: `409 transition_not_allowed` (no live transition leads from the task's
   status to the target; `detail.allowed` lists the transitions that do) and `409 condition_failed`
   (`detail.conditions` lists the failed condition codes). `GET /v1/tasks/{task}/transitions` (`task:read`) answers the
   transitions the task may take now, each with `to_status_id`, `category` and the conditions that fail for the caller
   (`blocked_by`), so no client evaluates a condition.
7. **Conditions** are a closed catalog of codes the hub evaluates over IDs, codes and numbers:
   `assignee_required`, `resolution_required`, `points_required`, `due_date_required`, `children_completed` (every
   child is in a `completed` status), `blockers_completed` (no task that `blocks` this one is open), `no_agent_working`
   (the task's attention category is not `working`) and `actor_in` with a list of `assignee`, `owner`, `admin`. A
   transition holds at most 8 conditions.
8. **Resolution.** Entering a `completed` status sets `resolution_id`: the one the request names, else the workflow's
   default; leaving `completed` clears it. Closed ⇔ `completed` stays: entering a `completed` status closes the task as
   `PUT …/fields {status: "completed"}` does today, leaving it reopens the task without an agent.
9. **`PUT /v1/tasks/{task}/fields` stays compatible.** `status: <code>` means "move to the default status of that
   category": a task already in that category is unchanged (`200`); otherwise the hub applies the move as a
   transition with the same checks and refusals. With the default workflow that is exactly today's behaviour. The
   route also takes `status_id` (the same as the transition route). Views, the import (`task import` writes `status`)
   and the counts by status (`by_status`) keep reading the category.
10. **The hub's own status changes always apply.** The first prompt of a captured task (`todo` → `inProgress`), a
    close (→ `completed`, default resolution) and a reopening follow facts that have happened; they move the task to
    the `category_default` status of the target category without a transition or condition check and are audited as
    `task.fields` with `system: true`.
11. **The agent's own state stays separate.** The task state, the attention record and the status mark (ADR-108) are
    unchanged and never derive from a workflow status; a status never starts or stops an agent except through the
    existing close. Both are shown: the status lozenge and the status mark.
12. **Editing a workflow.** `PUT /v1/orgs/{org}/workflows/{workflow}` (org admin) takes the full structure and
    `expected_version` (`409 conflict` with `detail.version` when another change came first). A status, transition or
    resolution of the stored version that the body omits is refused (`400 request_invalid`); it is archived by
    `archived: true`. Archiving a status that tasks hold needs `move_to` (a live status of the same category), and the
    hub moves those tasks in the same transaction, at most 5 000 (`413 quota_exceeded` beyond, scope `workflow`: the
    admin moves tasks first). `POST …/archive` and `…/unarchive` archive a workflow no topic uses.
13. **Assigning a workflow to a topic.** `PUT /v1/orgs/{org}/topics/{topic}/workflow` `{workflow_id | null, mapping}`
    (org admin): `mapping` names for every status of the old workflow that a task of the topic holds the status of
    the new one; a missing one is `400 request_invalid`. The hub records the change (`workflow_change`) and a job
    `work.workflow_change` moves the tasks in batches of 500 outside the request; until it is done
    `topic_workflow.change_pending` is true and the topic's tasks refuse transitions with `409 conflict` (`detail.reason` `workflow_change`). Each moved
    task gets a `task.fields` audit row with `reason: workflow_change`.

**Zero knowledge.**

| Data | Where | Who sees it in clear |
|---|---|---|
| workflow, status, transition and resolution IDs, category, position, flags, condition codes | hub tables | the hub (IDs and codes) |
| a task's status ID, resolution ID and the time of its last status change | `hub.task` | the hub |
| names of workflows, statuses, transitions and resolutions | `workflow.profile`, sealed (org key) | members |

**Contracts.** `api/workflows.*`, `api/workflow-put.*`, `api/workflow-archive.*`, `api/topic-workflow-put.*`,
`api/task-transition.*`, `api/task-transitions.*`; `api/objects.json` (`workflow`, `workflow_status`,
`workflow_transition`, `workflow_resolution`; `task_row` gains `status_id`, `resolution_id`, `status_at`);
`api/task-fields-put.request.json` (optional `status_id`, `resolution_id`); `common.json` (`workflow_condition`);
`events/workflow.profile.json`; `enums/error-codes.json` (`transition_not_allowed`, `condition_failed`);
`audit/task.fields.json` (optional `status_id`, `from_status_id`, `transition_id`, `resolution_id`, `system`,
`reason`); `audit/workflow.put.json`, `audit/workflow.archive.json`, `audit/topic.workflow.json`;
`changes/WM-02.md`.

**Bounds.** 50 live workflows per organization, 30 live statuses, 200 live transitions and 20 live resolutions per
workflow; beyond `413 quota_exceeded`.

**Routes and commands.** `GET /v1/orgs/{org}/workflows` and `GET /v1/orgs/{org}/workflows/{workflow}` (org member);
the routes above. Agent tool: `workflow list|show|create|edit|archive|unarchive --org`, `topic workflow set --org
--topic --workflow [--map OLD=NEW]`, `task transition --task --to <status> [--resolution]`, `task transitions --task`;
`task edit --status` keeps its meaning (item 9).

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
2. **Types of a topic.** `topic_type` (`id`, `topic_id`, `issue_type`, `type_id` NULL, `position`, `hidden_at`) lists
   the types a topic offers; a topic without rows offers the five built-in ones. A hidden type stays on the tasks
   that hold it and is offered no more.
3. **Hierarchy.** `task.parent_id` NULL → `task`. The hub enforces: parent and child are tasks of one organization;
   the parent's level is exactly one above the child's (epic → standard → subtask); a task of level `subtask` has a
   parent (`400 request_invalid` `/parent_id` without one); an epic has none. Rights: `task:write` on the child and
   `task:read` on the parent. A change of type that breaks the levels of the task's parent or children is
   `409 hierarchy_invalid`. A parent holds at most 500 children (`413 quota_exceeded`, scope `task`). A parent in a
   workgroup the reader cannot read shows as "a task you cannot read", as a link does (ADR-455 §4).
4. **Children and progress.** `GET /v1/tasks/{task}/children` (`task:read`) answers the readable children by rank and
   `progress {total, todo, inProgress, completed, points_total, points_completed}` over all children, computed by the
   hub; every `task_row` carries `children {total, completed}` for the progress on cards and lists.
5. **Epic colour.** `task.color` (one of the eight colour names of the labels, ADR-455 §3; only on a task of level
   epic) colours the epic badge on its children's cards.
6. **Keys: a sealed prefix and a hub number.** The key of a task is `<prefix>-<number>`:
   - The **number** is the hub's: `topic_key_counter` (`topic_id`, `org_id`, `last`) counts per topic, and `task_key`
     (`topic_id`, `number`, `task_id`, `org_id`, `assigned_at`, `current`) holds every key ever given. The hub assigns
     the next number, under the row lock of the counter, when a task gets a topic (at creation or by a move). A task
     moved to another topic gets a key there; its old row stays with `current` false and keeps resolving to the task.
     A number is never reused. The migration numbers the existing tasks of each topic by `created_at`, `id`.
   - The **prefix** is text chosen by people and abbreviates the topic's name, so it is sealed: org-scope kind
     **`topic.work`** (`ref` = the topic ID, org admin) `{key, former_keys}` with `key` matching
     `^[A-Z][A-Z0-9]{1,9}$` and at most 10 former keys, which keep old keys in old texts resolving after a rename.
     The clients check that no other topic of the organization uses the key or a former key before they write (every
     member reads every `topic.work` of the organization, so the check is complete, unlike the unique text of ADR-455
     §2); two writers in the same instant can still collide, and both topics then show "key not unique".
   - A task without a topic, or of a topic without a key, shows its existing handle `#<number>`.
   - `task_row` carries `key {topic_id, number}`; both clients compose the text. `GET
     /v1/orgs/{org}/topics/{topic}/keys/{number}` (org member) answers `{task_id}` for a readable task, else `404`.
7. **Keys everywhere.** Both clients show the key wherever a task is named (rows, cards, the task page, links, the
   history, notifications, the title of the browser tab) and accept `KEY-123` and `#42` wherever a task is named
   (`--task` of every command, the search field, the query language, the link dialog). In chat, whiteboard and
   description texts a key is turned into a link by the reader's client; the text itself is unchanged and sealed.
8. **Existing key lists (`SEC-NNN`).** The unique text field stays what it is. A topic adopts its list once:
   `POST /v1/orgs/{org}/topics/{topic}/keys/adopt` `{items: [{task_id, number}]}` (org admin, at most 500 items per
   call) gives each task the named number when it is free and positive (the task's former key row stays, no
   longer `current`) and raises the counter to the highest; `agent-platform topic key adopt --org --topic --field <name>` reads the sealed values, parses `<prefix>-<number>`, shows what it
   would do (dry run by default) and with `--apply` writes the topic's key and calls the route. Afterwards the field
   can be archived; nothing is removed.

**Zero knowledge.**

| Data | Where | Who sees it in clear |
|---|---|---|
| type code, type ID, level, icon code, colour name, parent ID, key number, topic settings | hub tables | the hub (IDs, codes, numbers) |
| names of own types | `type.profile`, sealed (org key) | members |
| key prefix and former prefixes | `topic.work`, sealed (org key) | members |

**Contracts.** `api/task-fields-put.request.json` and `api/tasks-create.request.json` (optional `issue_type`,
`type_id`, `parent_id`, `color`); `api/task-children.*`, `api/issue-types.*`, `api/issue-type-put.*`,
`api/topic-types-put.*`, `api/topic-key.*`, `api/topic-keys-adopt.*`; `api/objects.json` (`task_row` gains
`issue_type`, `type_id`, `parent_id`, `color`, `children`, `key`); `common.json` (`issue_type`, `issue_level`,
`work_icon`); `events/type.profile.json`, `events/topic.work.json`; `enums/error-codes.json` (`hierarchy_invalid`);
`audit/task.fields.json` and `audit/task.create.json` (the new fields), `audit/task.key.json`,
`audit/issue_type.put.json`, `audit/topic.types.json`; `changes/WM-03.md`.

**Bounds.** 50 live own types per organization; 500 children per parent; 500 items per adoption call.

**Routes and commands.** `GET /v1/orgs/{org}/issue-types`, `PUT /v1/orgs/{org}/issue-types/{type}`, `POST
…/issue-types/{type}/archive|unarchive` (org admin); `GET|PUT /v1/orgs/{org}/topics/{topic}/types`; the routes above.
Agent tool: `type list|create|edit|archive --org`, `topic types --org --topic [--set …]`, `topic key set|adopt`,
`task capture|edit --type --parent --color`, `task children --task`.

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
   tasks of each organization by `created_at`, `id` with evenly spaced ranks of eight characters.
2. **Moving.** `POST /v1/tasks/rank` `{task_ids (1–100, in their new order), before_task_id | after_task_id}`
   (`task:write` on each moved task, `task:read` on the anchor, one organization) answers `{ranks: [{task_id,
   rank}]}`; audit `task.rank` on each moved task. When a midpoint would exceed 40 characters the hub spreads the
   ranks of up to 200 neighbours evenly in the same transaction; such a rewrite changes no order, writes no audit row
   and is not kept in `row_history` (02-data-model.md §2.10, class `cursor`).
3. **Boards.** `board` (`id`, `org_id`, `topic_id`, `mode` `scrum` | `kanban`, `swimlane` `none` | `assignee` |
   `epic` | `urgency`, `estimate` `points` | `time` | `count`, `completed_days`, `backlog_split`, `position`,
   `version`, `created_by`, `created_at`, `archived_at`), `board_column` (`id`, `board_id`, `position`, `wip_max`
   NULL, `archived_at`) and `board_column_status` (`id`, `board_id`, `column_id`, `status_id` NULL, `category` NULL,
   `ended_at`: a status of the topic's workflow, or a category of the default workflow, belongs to at most one column
   at a time; a changed map ends the old row and adds one; a status in no column is not on the board). Names are sealed in the org-scope kind **`board.profile`** (`ref` = the board ID,
   org admin) `{name, columns: {<column id>: <name>}, quick_filters: [{id, name, query}]}` (at most 10 quick
   filters, each a query of section 6).
4. **The default board is computed.** A topic without a board row has one board all the same: `GET
   /v1/orgs/{org}/topics/{topic}/boards` answers it with `board_id` null – mode `kanban`, one column per live status
   of the topic's workflow in its order, named after the status, no limits. Saving its configuration creates the row
   (`PUT /v1/orgs/{org}/boards/{board}` with a client-chosen UUIDv7, org admin, `expected_version`).
5. **The board view is computed by the hub.** `GET /v1/orgs/{org}/boards/{board}/view` `?sprint=active|<id>|none
   &lane=<key>&q=<hub predicate>` (org member; over the tasks of the board's topic in the workgroups the caller reads)
   answers `{columns: [{column_id, status_ids, count, wip_max, over_limit, cards}], lanes: [{key, count}], summary:
   {by_category, points {total, completed}, sprint}, transitions}`: `cards` are the first ten rows of the column by
   rank, `transitions` the live transitions of the workflow (which columns a card may be dropped on), `over_limit`
   the hub's comparison of `count` with `wip_max`. `GET …/boards/{board}/columns/{column}/cards` `?lane=&cursor=`
   pages a column by rank. A `completed` column shows the tasks completed in the last `completed_days` days (default
   14) in kanban mode and the sprint's tasks in scrum mode.
6. **Swimlanes** group the cards of every column by assignee, by epic (the parent of level epic, or the parent's
   parent), by urgency or not at all; `lanes` names each lane with its count (IDs and codes; the client shows names).
   Cards without a value form the lane "No assignee" / "No epic", shown last.
7. **WIP limits warn, they do not refuse.** A column over its `wip_max` is marked (`over_limit`), as on a Jira board;
   the transition still applies. Refusing belongs to a workflow condition, not to one board of several.
8. **Drag and drop.** Dropping a card on another column is one request: `POST /v1/tasks/{task}/transition` with the
   target status and `rank {before_task_id | after_task_id}`, applied in one transaction. While a card is dragged the
   columns no live transition leads to are dimmed and take no drop; a column of several statuses shows one drop zone
   per reachable status. A refused drop (`condition_failed`) returns the card and says which condition failed, with
   the control that fixes it (assign, set the resolution). Reordering inside a column is `POST /v1/tasks/rank`.
   Keyboard: a focused card is picked up with Space, moved with the arrow keys, dropped with Space and released with
   Escape, each step announced in a live region; every card also has the menu "Move to …", so no function needs a
   pointer, a hover or a drag (06-web.md §12.1, §12.3).
9. **The situation board stays.** The board of ADR-108 remains the third mode of the dashboard's view switch with its
   code `board` in saved views; only its label changes to "Situations" / "Situationen", so that "Board" names one
   thing (criterion C10).

**Zero knowledge.**

| Data | Where | Who sees it in clear |
|---|---|---|
| rank, board and column IDs, mode, swimlane and estimate codes, limits, the status-to-column map | hub tables | the hub |
| board and column names, quick filters (names and query texts) | `board.profile`, sealed (org key) | members |

**Contracts.** `api/task-rank.*`, `api/boards.*`, `api/board-put.*`, `api/board-archive.*`, `api/board-view.*`,
`api/board-column-cards.*`; `api/objects.json` (`board`, `board_column`, `board_card` = `task_row`; `task_row` gains
`rank`); `api/tasks-list` gains `order=rank`; `events/board.profile.json`; `audit/task.rank.json`,
`audit/board.put.json`, `audit/board.archive.json`; `vectors/rank.json` (midpoints, ends, the spread);
`changes/WM-05.md`.

**Bounds.** 20 live boards per topic, 20 live columns per board, 100 tasks per rank request, 10 quick filters.

**Commands.** `board list|show|create|edit|archive --org --topic`, `board view --board [--sprint] [--lane]`, `task
rank --task … --before|--after <task>`.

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
   has sprints.
2. **A task is in at most one sprint**: `task.sprint_id` NULL → `sprint`, set with `PUT /v1/tasks/{task}/fields`
   `{sprint_id}` or for several tasks with `POST /v1/orgs/{org}/sprints/{sprint}/tasks` `{task_ids (1–100),
   rank?}` (`task:write` on each). Only a `future` or `active` sprint of a board of the task's topic takes tasks.
   Sub-tasks follow their parent and are never planned on their own; an epic is in no sprint.
3. **Start and complete.** `POST …/sprints/{sprint}/start` `{start_date, end_date}` (org member; `409 conflict` while
   the board has an active sprint, `400` for an empty sprint or `end_date` before `start_date`) and `POST
   …/sprints/{sprint}/complete` `{move_open_to: "backlog" | <sprint id>}`: the tasks that are not in a `completed`
   status move to the backlog or to the named `future` sprint in the same transaction, the completed ones stay in the
   closed sprint for good. A sprint that was never started is archived (`POST …/archive`), a closed one never changes.
4. **Story points.** `task.points` is a number from 0 to 9999.5 in steps of 0.5, NULL without an estimate, set with
   the fields route. What a board counts is its `estimate`: points, the time estimate of section 9 or the number of
   tasks.
5. **The backlog** of a board is computed by the hub: `GET /v1/orgs/{org}/boards/{board}/backlog` answers `{sprints:
   [{sprint, count, points, completed_points, cards}], backlog: {count, points, cards}}` – the active and the future
   sprints in their order and the tasks of the topic that are in no sprint and in no `completed` status, without
   epics and sub-tasks, each list with its first ten rows by rank; `GET …/backlog/tasks?sprint=<id>|none&cursor=`
   pages one list. Dragging a row between the lists sets `sprint_id` and the rank in one request (`POST
   …/sprints/{sprint}/tasks` with `rank`, or `…/sprints/none/tasks` for the backlog).
6. **Kanban mode** has no sprints. With `backlog_split` the tasks in the workflow's `initial` status are the board's
   backlog (the Backlog page lists them, the board hides that column); without it the Backlog page is not offered.
7. **What a sprint was** is read from the audit rows (`task.fields` with `sprint_id`, `points`, `status_id`;
   `sprint.start`, `sprint.complete`) through the projection of section 7; no second log is written.

**Zero knowledge.**

| Data | Where | Who sees it in clear |
|---|---|---|
| sprint ID, board, number, state, dates, who started and completed it; a task's sprint ID and points | hub tables | the hub |
| sprint name and goal | `sprint.profile`, sealed (org key) | members |

**Contracts.** `api/sprints.*`, `api/sprint-put.*`, `api/sprint-start.*`, `api/sprint-complete.*`,
`api/sprint-archive.*`, `api/sprint-tasks.*`, `api/board-backlog.*`, `api/board-backlog-tasks.*`; `task_row` gains
`sprint_id`, `points`; `events/sprint.profile.json`; `audit/sprint.create.json`, `audit/sprint.edit.json`,
`audit/sprint.start.json`, `audit/sprint.complete.json`, `audit/sprint.archive.json`; `changes/WM-07.md`.

**Bounds.** 50 `future` sprints per board; a sprint holds at most 1 000 tasks; `end_date` at most 90 days after
`start_date`.

**Commands.** `sprint list|show|create|edit|start|complete|archive --board`, `sprint add|remove --sprint --task …`,
`backlog show --board`, `task edit --points --sprint`.

**Alternatives.** *Sprints as labels or a custom field:* sealed, so the hub could neither keep one active sprint nor
compute a burndown. *Points sealed:* every figure of a sprint would be computed in the clients against E-58.
*Several sprints per task:* Jira's history of past sprints is here the audit history; one current sprint keeps the
board and the reports unambiguous.

### 5. Start date, due date and the timeline

**Decision.**

1. **Two standard fields.** `task.start_date` and `task.due_date` (dates, NULL; `start_date` ≤ `due_date` when both
   are set), set with the fields route and at creation, shown in the detail column, as table columns and filters, and
   in the history. A date is a calendar day without a time zone. "Overdue" is the comparison of `due_date` with the
   reader's local day, as every day range of the dashboard is the reader's (ADR-455 §6); it marks an open task only.
2. **The timeline is computed by the hub.** `GET /v1/orgs/{org}/topics/{topic}/timeline` `?from=&to=&parent=<task>
   &cursor=` (org member) answers the epics of the topic by rank – with `parent` the children of one epic – each with
   its dates, its `span {start, due}` (its own dates, else the earliest start and the latest due date of its
   children), its children's progress, and `links`: the `blocks` links between the answered rows with `late` true
   where the blocking task is due after the blocked one starts.
3. **Editing on the timeline** writes the two fields: dragging a bar moves both dates, dragging an end changes one;
   the keyboard moves a focused bar by a day (arrow keys) or a week (with Shift) and changes its end with Alt. A
   refused value returns the bar. A row without dates shows "Set dates" and is placed by a click or the keyboard.
4. **Zoom** week, month and quarter change the scale of the same window; the window never scrolls sideways
   (criterion C12): "Earlier" and "Later" page it, and "Today" returns.

**Zero knowledge.** `start_date`, `due_date` at `hub.task`: dates, seen by the hub like every time of a task.

**Contracts.** `api/task-fields-put.request.json`, `api/tasks-create.request.json`, `task_row` (`start_date`,
`due_date`); `api/workgroup-tasks.request.json` (`due_before`, `due_after`, `order=due`); `api/topic-timeline.*`;
`audit/task.fields.json`; `changes/WM-09.md`.

**Bounds.** A window of at most 731 days; pages of `LIST_MAX` rows; at most 1 000 links per answer.

**Commands.** `task edit --start --due` (a date or empty), `timeline show --org --topic [--from --to] [--epic]`.

**Alternatives.** *Dates as a custom field of type date (ADR-455):* sealed, so no hub order, no timeline and no
"due" trigger. *Dependencies of their own:* the `blocks` link is the dependency already.

### 6. The query language

**Context.** The dashboard filters by fixed controls. The order asks for a language like JQL beside them, usable in
the dashboard, in saved views, by the API and by the agent tool.

**Decision.**

1. **One grammar, one vector file, two parsers.** The grammar is `contracts/query/grammar.ebnf` (below), the fields
   and functions are `contracts/query/fields.json`, and `contracts/vectors/query.json` holds the shared cases: text →
   syntax tree, tree and names → hub predicate and client rest, every error with its code and position, and the
   completions at a cursor. The web client (`web/src/core/query/`, TypeScript) and the agent tool
   (`src/agent_platform/query/`, Python) each implement parser, resolver, splitter and completion and are tested
   against the same file, as the crypto vectors are.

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
   `resolution`, `points`, `created`, `updated` (last activity), `resolved` (closed), `statusChanged`, `start`, `due`,
   `originalEstimate`, `remainingEstimate`, `timeSpent`, `watcher`, `workgroup`, `agent` (the situation of ADR-108),
   `rank` (order only). Evaluated by the **client** over opened sealed values: `text` (title and description), `title`,
   `description`, `label`, `repo`, `githubOrg` and every custom field `cf["<name>"]`.
3. **Functions.** Resolved by the hub: `currentUser()`, `openSprints()`, `futureSprints()`, `closedSprints()`,
   `childrenOf(key)`, `linkedTasks(key [, kind])`, `watchedByMe()`. Resolved by the client into dates before the
   request, in the reader's time zone: `now()`, `startOfDay()`, `endOfDay()`, `startOfWeek()`, `endOfWeek()`,
   `startOfMonth()`, `endOfMonth()`, each with an optional offset (`startOfWeek(-1w)`), and a bare duration (`due <=
   3d`, `created >= -7d`). So a shared view with `assignee = currentUser()` selects by each reader.
4. **Names never reach the hub.** A value that is a name (a status, type, sprint, topic key, person, label, workgroup)
   is resolved by the client to its ID through the sealed profiles and the member directory; a name that matches
   nothing or several things is the error `value_unknown` or `value_ambiguous` at its position. The request carries
   the **resolved tree**, not the text: `POST /v1/orgs/{org}/tasks/search` `{where, order, cursor, limit}` and `POST
   /v1/orgs/{org}/tasks/count` `{where, group_by?}` (org member; over the readable workgroups; `where` a tree of
   `{and|or|not}` nodes and leaves `{field, op, value}` over hub fields with IDs, codes, numbers and dates; schema
   `api/tasks-search.request.json`). The hub validates the tree, compiles it to one parameterised statement
   (`agent_hub.work.search`) and answers `task_row` pages; `group_by` is one of `status`, `statusCategory`, `type`,
   `priority`, `assignee`, `sprint`, `project`, `parent`.
5. **Splitting.** The client splits the resolved tree at the top-level `AND`: a conjunct that names only hub fields
   goes to the hub; every other conjunct (a sealed field, or an `OR`/`NOT` that mixes sealed and hub fields) is the
   **client rest**, evaluated over the opened `task.meta` and `task.fields` of the rows the hub answers, with the
   bounded scan of ADR-086 and its count ("searched n tasks", "search further"). A query without a client rest is
   exact and counted by the hub; one with a rest shows the count of searched tasks. `ORDER BY` a hub field is the
   hub's order; a sealed field sorts the loaded rows and offers "load all", as the table does (ADR-455 §5).
6. **Where it is used.** The dashboard gets one switch "Filters | Query" above its filter bar: the query field with
   completion (fields, operators, values of the field at the cursor, functions) and inline errors; the simple filters
   translate to a query one way ("Show as query"). A query is kept in a **saved filter**: org-scope kind
   **`filter.profile`** (`ref` = the filter ID, org member, owned by its author as a view is, ADR-455 §6) `{name,
   shared, query, deleted?}`, listed with the saved views; `view.profile` stays unchanged, so an older client keeps
   every view. Quick filters of a board, gadgets (section 7) and rule conditions (section 8) use the same language.
   Agent tool: `task search --org --query "<text>" [--limit] [--count] [--group-by]`, `task filter
   save|list|show|rename|share|delete`. Session tool: `list_tasks` gains `query`.
7. **Text in an address.** A query text names sealed things, so the web client keeps it in the fragment
   (`#query=…`), never in the path or the query string, which reach the hub on a reload (criterion C4).

**Zero knowledge.** The hub sees the resolved tree of a search (IDs, codes, numbers, dates) in a request and never
stores it; the query text lives only in the client and sealed in `filter.profile`, `board.profile` and
`dashboard.profile`.

**Contracts.** `query/grammar.ebnf`, `query/fields.json`, `vectors/query.json`; `api/tasks-search.*`,
`api/tasks-count.*`; `common.json` (`query_field`, `query_op`, `query_group`); `events/filter.profile.json`;
the session tool `list_tasks` in `mcp/objects.json` (optional `query`); error codes of the parsers in `query/errors.json` (`syntax`, `field_unknown`,
`op_invalid`, `value_unknown`, `value_ambiguous`, `value_type`, `function_unknown`, `too_long`, `too_deep`);
`changes/WM-10.md`.

**Bounds.** As in item 1; the hub refuses a tree beyond them with `400 request_invalid` and runs a search with a
statement timeout of 5 s (`503 unavailable` beyond, never a partial answer).

**Alternatives.** *The text parsed by the hub:* one parser, but names are sealed, so the hub could not resolve
`status = "In Review"`. *Everything evaluated in the client:* no exact counts and a scan for every query. *Extending
`view.profile` with a query:* its schema is closed; an older client would drop the view or apply it without its query
and show wrong rows without notice.

### 7. Reports and dashboards

**Decision.**

1. **Source: projections of the audit rows.** Every change a report needs is already an audit row of the hub's
   chain (`task.create`, `task.fields` with status, sprint, points and topic, `task.close`, `sprint.start`,
   `sprint.complete`). Two projections [P] are written in the transaction of the audit row and rebuilt from the audit
   rows by `agent-hub rebuild-projections` (test: the rebuild equals the incremental state):
   - `work_status_change` (`org_id`, `wg_id`, `topic_id`, `task_id`, `at`, `kind` `created` | `moved` | `topic`,
     `from_status_id`, `from_category`, `to_status_id`, `to_category`);
   - `work_sprint_change` (`org_id`, `wg_id`, `sprint_id`, `task_id`, `at`, `kind` `added` | `removed` | `completed`
     | `reopened` | `estimate`, `points_delta`, `seconds_delta`).

   The rebuild covers the rows written before this ADR, so the status reports work for existing tasks. A reader
   counts only rows of workgroups the reader reads.
2. **The five reports**, each computed by the hub for a time zone the client names (`tz`, an IANA name; days are the
   reader's):
   - burndown and burnup: `GET /v1/orgs/{org}/sprints/{sprint}/report` `?tz=&unit=points|time|count` → `{days:
     [{day, scope, completed, remaining, ideal}], committed, completed, added, removed}` – one answer, two charts;
   - velocity: `GET /v1/orgs/{org}/boards/{board}/reports/velocity` `?sprints=7` → `{sprints: [{sprint_id, committed,
     completed}], average}` over the last closed sprints;
   - cumulative flow: `GET /v1/orgs/{org}/topics/{topic}/reports/flow` `?from=&to=&tz=` → `{days: [{day, by_status:
     {<status id | category>: count}}]}`;
   - created against resolved: `GET /v1/orgs/{org}/topics/{topic}/reports/created-resolved` `?from=&to=&tz=
     &bucket=day|week` → `{buckets: [{start, created, resolved}], totals}`;
   - sprint health (the gadget): `GET /v1/orgs/{org}/sprints/{sprint}/health` → `{days_left, days_total, scope,
     completed, in_progress, todo, scope_change, flagged}`.
3. **Dashboards with gadgets.** A dashboard is the org-scope kind **`dashboard.profile`** (`ref` = the dashboard ID,
   org member, owned by its author like a view) `{name, shared, gadgets: [{id, type, title?, filter_id? | query?,
   group_by?, board_id?, sprint?, report?}], deleted?}` with at most 12 gadgets of the types `filter_results` (the
   first ten rows of a saved filter and "Show all {n}" into the dashboard of tasks with that filter), `pie` (the
   count route's `group_by`; grouped by a sealed field the client counts the opened values with the bounded scan),
   `sprint_health`, `assigned_to_me` (the filter `assignee = currentUser() AND statusCategory != completed`),
   `created_resolved` and `report` (one of the reports as its key figure with a link to the report). The hub stores
   no dashboard table: the gadgets read the routes above.
4. **Nothing is deleted:** a dashboard is removed from the lists by `deleted: true` as a view is; the projections
   only grow.

**Zero knowledge.** The projections hold IDs, codes, numbers and times, derived from audit rows the hub holds
already; dashboard names, gadget titles and queries are sealed in `dashboard.profile` (org key, members).

**Contracts.** `api/sprint-report.*`, `api/sprint-health.*`, `api/board-velocity.*`, `api/topic-flow.*`,
`api/topic-created-resolved.*`; `events/dashboard.profile.json`; `common.json` (`report_unit`, `gadget_type`);
`changes/WM-12.md`.

**Bounds.** A range of at most 366 days and 1 000 points per series; 20 sprints for the velocity; 50 live dashboards
per person, 12 gadgets each.

**Commands.** `report burndown|burnup --sprint`, `report velocity --board`, `report flow|created-resolved --org
--topic [--from --to]`, `sprint health --sprint`, `dashboard list|show|create|edit|share|delete --org`; each prints
the hub's figures as JSON or a table.

**Alternatives.** *Snapshot tables written by a daily job:* a second copy of what the audit says (E-67), wrong for
every time zone but one, and empty for the past. *Reports computed in the client from the audit rows:* against E-58,
and a member may not read every audit row. *A dashboard table at the hub:* the layout is text and choice of people;
a sealed profile needs no table.

### 8. Automation rules

**Decision.**

1. **A rule is trigger → conditions → actions, in codes and IDs, and the hub runs it.** `automation_rule` (`id`,
   `org_id`, `topic_id` NULL = every topic, `trigger`, `trigger_params`, `conditions`, `actions`, `enabled`,
   `version`, `created_by`, `created_at`, `updated_by`, `updated_at`, `archived_at`); name and description are sealed
   in the org-scope kind **`automation.profile`** (`ref` = the rule ID, org admin) `{name, description}`.
2. **Triggers** (closed catalog): `task.created`, `task.status_changed` (`from`, `to`: status IDs or categories),
   `task.assigned`, `task.field_changed` (`field`: `urgency`, `points`, `sprint`, `parent`, `due_date`,
   `start_date`), `task.linked`, `children.all_completed` (the last open child of a task entered a `completed`
   status), `pr.opened` (a pull-request link of the task was registered), `pr.merged` (a device reported the outcome
   `merged` of a link of the task, `POST /v1/device/pr-outcomes`), `agent.finished` (the task's attention record left
   `working` for `done`), `sprint.started`, `sprint.completed`, `due.reached` (the hub's daily job, for open tasks
   whose `due_date` is the organization's current UTC day).
3. **Conditions**: a hub predicate of section 6 (`where`, hub fields only, evaluated on the task of the trigger) and
   the codes `no_agent_working` and `actor_is_person`. A condition over a sealed value is not offered: the hub cannot
   read it.
4. **Actions** (closed catalog, in order): `transition` (to a status or a category, with the workflow's checks),
   `assign` (a user, `owner`, `trigger_actor` or nobody), `set_field` (urgency, points, sprint `active` | `next` |
   none, parent, a date as an offset from the day of the run), `add_watcher`, `notify` (assignee, owner, watchers or
   named users; a content-free notification `automation.notice` whose reference is the rule) and
   **`offer_agent`**. No action writes a text: a title, a comment or a prompt is a signed, sealed event of a person
   or a device, which the hub cannot write.
5. **"Offer to start an agent."** The hub never starts an agent from a rule. `offer_agent` records an offer
   (`task_offer`: `id`, `task_id`, `rule_id`, `run_id`, `offered_at`, `answered_at`, `answer` `started` |
   `dismissed`, `answered_by`) and notifies the assignee, else the owner (`task.agent_offer`). The task page and the
   notification show "No agent is working on this task. Start one?" with "Start agent" – the existing start, the
   person's own first prompt (ADR-107 §5) – and "Not now"; `POST /v1/tasks/{task}/offers/{offer}/answer` records the
   answer. An open offer ends when an agent starts on the task by any way.
6. **Where and as whom a rule runs.** The change that triggers a rule writes an `automation_event` row in its own
   transaction; the hub job `work.automation` takes the events in order per organization, outside any request, and
   runs each matching enabled rule in one transaction per rule and task. The actor is the rule: audit rows of its
   changes carry `actor_kind: automation`, `actor_id` = the rule ID, and `rule_run` = the run ID; `on_behalf_of` is
   not set, because no person acted. A rule may change exactly the task of its trigger (for `children.all_completed`
   the parent, for a sprint trigger each task of the sprint), in every workgroup of the organization; `actor_in` of a
   transition counts a rule as `admin`.
7. **Every run is recorded.** `automation_run` [AO] (`id`, `rule_id`, `rule_version`, `org_id`, `task_id`, `trigger`,
   `event_id`, `at`, `result` `done` | `no_match` | `failed` | `loop_stopped` | `throttled`, `error_code`, `actions`
   – per action its code, target IDs and outcome –, `depth`, `cause_run_id`). `GET
   /v1/orgs/{org}/automation/rules/{rule}/runs` (org admin) and `GET /v1/tasks/{task}/automation-runs` (`task:read`)
   page them; the task history shows a change of a rule as "by rule <name>".
8. **Loop protection.** An event caused by a run carries that run and `depth + 1`; at depth 6 the run is
   `loop_stopped`. A rule does not run on a task again within one chain of causes. At most 100 runs per rule and
   1 000 per organization in an hour (`throttled`, recorded). A rule whose last 20 runs all failed is disabled by the
   hub (`enabled` false, audit `automation.disable` with `reason: failing`) and its author is notified.
9. **Certain data only** (REVIEW.md, "An automatic write on uncertain data"): a rule reads committed hub rows;
   `children.all_completed` is evaluated under the row lock of the parent over all children, whatever the caller
   reads; `pr.merged` fires only for a reported outcome, never for a missing one.
10. **Templates.** The rule dialog offers the three rules of the order ready to save: all sub-tasks completed → move
    the parent to its `completed` default; pull request merged → the same for the task; status enters `inProgress`
    and no agent works → `offer_agent`.

**Zero knowledge.**

| Data | Where | Who sees it in clear |
|---|---|---|
| rule structure (trigger, condition and action codes with IDs), state, versions, runs, offers | hub tables | the hub |
| rule name and description | `automation.profile`, sealed (org key) | members |

**Contracts.** `api/automation-rules.*`, `api/automation-rule-put.*`, `api/automation-rule-state.*` (enable, disable,
archive), `api/automation-runs.*`, `api/task-automation-runs.*`, `api/task-offer-answer.*`; `common.json`
(`automation_trigger`, `automation_action`, `automation_result`); `events/automation.profile.json`; audit
`automation.put`, `automation.enable`, `automation.disable`, `automation.archive`, `task.offer`, `task.offer_answer`
and the actor kind `automation` of an audit row (`common.json`, beside `main_agent` and `subagent`); notification
kinds `automation.notice`,
`task.agent_offer`; `changes/WM-14.md`.

**Bounds.** 200 live rules per organization and 50 per topic; 5 conditions and 10 actions per rule; the limits of
item 8.

**Commands.** `automation list|show|create|edit|enable|disable|archive --org [--topic]` (a rule as flags or as a JSON
file `--file`), `automation runs --rule | --task`, `task offer answer --task --offer --start|--dismiss`.

**Alternatives.** *Rules run by a client or by a device:* nothing runs while no browser is open, and a device
decides nothing (E-71). *Rules that start an agent:* the hub cannot write the prompt, and an automatic start spends
a subscription without a person's decision. *An audit action per run beside the run table:* the same fact twice
(E-67); the changes of a run are ordinary audit rows that name the run.

### 9. Watchers, notifications, time logging and estimates

**Decision.**

1. **Watchers.** `task_watcher` (`id`, `task_id`, `org_id`, `user_id`, `since`, `source` `manual` | `creator` |
   `assignee` | `mention` | `rule`, `ended_at` NULL, `ended_by`); one open row per task and user; unwatching sets
   `ended_at` and keeps the row (as `task_pin` does). The creator, each assignee and each mentioned person start
   watching automatically; a person who unwatched is not re-added by `creator` or `assignee`. `PUT` and `DELETE
   /v1/tasks/{task}/watch` (`task:read`, oneself), `POST /v1/tasks/{task}/watchers` `{user_id}` (`task:write`; the
   user reads the task, else `400`), `GET /v1/tasks/{task}/watchers`.
2. **Notifications** stay content-free rows of `hub.notification` (recipient, kind, IDs). New kinds:
   `task.assigned` (to the new assignee), `task.status` and `task.changed` (to the watchers: a transition; a change of
   assignee, sprint, parent, dates or urgency), `task.mentioned`, `task.due` (to the assignee on the day before and
   on the due day, the hub's daily job), `task.agent_offer`, `automation.notice` and `sprint.state` (to the assignees
   of its tasks when a sprint starts or completes). The acting person is never notified of their own change; while an
   unread notification of the same recipient, task and kind exists no second one is written. Push follows the
   existing rules of 06-web.md §10.6.
3. **Preferences** are stored centrally ([E-50](../KONZEPT.md#e-50)): `PUT /v1/me/settings` gains
   `work_notifications {assigned, status, changed, mentioned, due, offer, sprint}` (booleans, default true), read
   with `GET /v1/me`.
4. **Mentions.** A mention is written in the sealed text as `@[<name>](user:<user id>)` and rendered as the
   person's current name. The hub cannot read the text, so the writer's client names the people: `POST
   /v1/tasks/{task}/mentions` `{event_id, user_ids (1–20)}` (`task:write`; `event_id` an event of this task the caller
   wrote; a user who does not read the task is answered in `skipped` and not notified); `task_mention` (`id`, `org_id`,
   `task_id`, `event_id`, `user_id`, `by_id`, `at`) keeps each once, so a repetition notifies nobody twice. The
   mention picker offers the members who read the task. (`web/src/core/github/mention.ts` has another job: GitHub logins in pull-request
   texts.)
5. **Time logging.** `work_log` (`id`, `org_id`, `wg_id`, `task_id`, `user_id`, `started_at`, `seconds` 60–604 800,
   `created_at`, `created_by`, `voided_at` NULL, `voided_by`, `replaces_id` NULL). A log is never changed or deleted:
   an edit voids the row and adds one that names it in `replaces_id`. The optional note is sealed in the
   workgroup-scope kind **`task.worklog`** (`task` set, `ref` = the work-log ID, right wg write) `{note}` (at most
   500 characters). `POST /v1/tasks/{task}/worklogs` `{worklog_id, started_at, seconds, user_id?, adjust?,
   remaining_seconds?}`, `GET /v1/tasks/{task}/worklogs`, `POST /v1/tasks/{task}/worklogs/{worklog}/void`
   (`task:write`; another person's log: org admin).
6. **Estimates.** `task.estimate_seconds` (original) and `task.remaining_seconds`, set with the fields route. Logging
   work lowers the remaining estimate by the logged time, not below zero (`adjust: auto`, default), sets it
   (`adjust: set` with `remaining_seconds`) or leaves it (`adjust: leave`). `task_row` carries `time {original,
   remaining, spent}`; `spent` is the hub's sum of the live logs, and a parent also carries `time_children` (the sums
   over its children).
7. **Units** are presentation: both clients read and write `2w 3d 4h 30m` with a day of 8 hours and a week of 5
   days (the Jira defaults); the hub stores seconds.

**Zero knowledge.**

| Data | Where | Who sees it in clear |
|---|---|---|
| who watches which task since when and why; who logged how many seconds on which task when; estimates; who was mentioned in which event | hub tables | the hub (IDs, numbers, times) |
| the note of a work log, the text around a mention | `task.worklog` and the mentioning event, sealed (workgroup key) | readers of the workgroup |

**Contracts.** `api/task-watch.*`, `api/task-watchers.*`, `api/task-mentions.*`, `api/task-worklogs.*`,
`api/task-worklog-post.*`, `api/task-worklog-void.*`; `api/me-settings` (`work_notifications`); `task_row`
(`watching`, `watchers`, `time`, `time_children`); `events/task.worklog.json`; `common.json`
(`notification_kind` additions, `watch_source`, `worklog_adjust`); audit `task.watch`, `task.unwatch`,
`task.mention`, `task.worklog`, `task.worklog_void`; `changes/WM-16.md`.

**Bounds.** 200 open watchers per task; 20 people per mention request; 2 000 live work logs per task.

**Commands.** `task watch|unwatch --task`, `task watchers --task [--add USER]`, `task log-work --task --time 2h30m
[--started] [--note] [--remaining]`, `task worklogs --task [--void ID]`, `task edit --estimate --remaining`,
`notifications settings [--set KIND=on|off]`.

**Alternatives.** *Mentions found by the hub:* it cannot read the text. *Notification texts ("status changed to
Done"):* content at the hub; the client composes the sentence from the IDs. *Time as a custom field:* sealed, no sums,
no burndown by time.

### 10. Navigation and visual design

**Decision.**

1. **Places** (every view once, [E-61](../KONZEPT.md#e-61), ADR-642; the routes are 06-web.md §2.4 and §5.7):

   ```
   Tasks                                   (category `work`)
     ├─ All tasks                          /o/:org/tasks                       (unchanged; gains the query, saved filters)
     ├─ Projects                           /o/:org/projects                    the topics as projects, ten most recent
     │    ├─ every project                  /o/:org/projects/all
     │    └─ one project                    /o/:org/p/:topic                    → its board
     │         ├─ Board                     /o/:org/p/:topic/board              (?board=, column sub-page …/board/:column)
     │         ├─ Backlog                   /o/:org/p/:topic/backlog            (sub-page …/backlog/all)
     │         ├─ Timeline                  /o/:org/p/:topic/timeline           (sub-page …/timeline/all)
     │         ├─ Reports                   /o/:org/p/:topic/reports            (one report: …/reports/:report)
     │         └─ Settings                  /o/:org/p/:topic/settings           (…/types, …/board, …/automation,
     │                                                                           …/automation/runs)
     ├─ Dashboards                         /o/:org/dashboards                  (one: /o/:org/dashboards/:dashboard)
     ├─ Pull requests, Who started whom, Whiteboards                           (unchanged)
   Organization
     └─ Workflows                          /o/:org/workflows                   (one: /o/:org/workflows/:workflow)
   ```

   `:topic` is the topic's ID, never its key: a path reaches the hub on a reload and the key is sealed. A workflow is
   shared by topics, so it has one place in the organization; a project's settings show which workflow it uses with a
   link to it. The fields of a topic keep their one place (the dialog "Fields of this topic", ADR-455 §2); the
   settings link to it.
2. **Sidebar.** From `lg` the sidebar shows, below "Tasks" while a project is open, the project (its name and key)
   and its five views as a third level of the tree; below `lg` the five views are the page bar of the category
   (`CategoryNav`), and on a phone the bar stays as it is. This extends 06-web.md §12.1; no entry of the top level
   changes.
3. **Top bar.** The header keeps holding no navigation (ADR-765). It gains two actions as discovered header items
   (`web/src/ui/shell/header/work.tsx`): a search field (a key, a title or a query; `/` focuses it) and the primary
   button "Create" (`c`), on a phone two 44 px icon controls.
4. **Create from everywhere.** "Create" opens the one capture form (`CaptureForm`, extended by type, parent, sprint,
   points and dates) as a dialog, on a phone as a sheet, preset from where the person is (the project, the sprint,
   the parent). The existing "Capture task" buttons open the same dialog; there is no second form.
5. **The task page** (`/o/:org/t/:task`, tab Details) gets two columns from `lg`: on the left the key and type, the
   title, the description, the children with their progress, the links, the fields of the topic and the activity; on
   the right the detail column: the status button (the lozenge; its menu lists the hub's transitions, a blocked one
   with its reason), assignee, reporter, type, priority, labels, sprint, epic or parent, start and due date, points,
   time tracking with "Log work", watchers. Below `lg` the detail column is a compact block above the content. The
   existing parts are reused (`TaskFields`, `TaskCustomFields`, `TaskLinks`); the other tabs are unchanged. The status
   mark of the agent stays beside the lozenge.
6. **Theme and tokens.** The web client has no dark mode today; the order asks for light and dark. Package WM-04
   introduces the theme for the whole client, not for the new pages alone: the neutral and blue scales of §12.3a
   become CSS variables with a light and a dark set, surfaces use the semantic tokens `surface`, `surface-raised`,
   `border`, `text`, `text-muted`, and the theme is `system` (default, `prefers-color-scheme`), `light` or `dark` –
   a setting of the person stored at the hub (`PUT /v1/me/settings` `theme`). New tokens:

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
   notices; no icon, logo, font or artwork of Atlassian is used, and the product never shows the name "Jira". Type
   icons: epic (a lightning bolt, purple), story (a bookmark, green), task (a checked square, blue), bug (a bug,
   red), sub-task (a branch, blue), own types one of 24 icon codes. Priority icons for the four urgencies: double
   chevron up (urgent, red), chevron up (high, amber), equals (normal, gray), chevron down (low, blue). Each icon has
   an accessible name. An avatar is the person's initials on one of the eight colours, chosen by the user ID; there
   is no picture upload.
8. **Keyboard shortcuts** (`web/src/core/shortcuts/`, one registry): `c` create, `/` search, `j` / `k` next and
   previous row or card, `o` or Enter open, `.` the command palette (also Ctrl+K / ⌘K), `e` edit, `a` assign, `i`
   assign to me, `w` watch, `g` then `b` / `l` / `t` / `r` board, backlog, timeline, reports, `?` the list of
   shortcuts, Escape close. A single-key shortcut is inactive while a text field, the terminal or a dialog's text
   input has the focus, and all of them can be switched off (`PUT /v1/me/settings` `shortcuts`, WCAG 2.1.4).
9. **Command palette.** Lists the actions for the focused or open task (the hub's transitions, assign, sprint,
   watch, log work, copy key, copy link), the places of the tree and a jump to a key; it is a dialog with a filtered
   list of at most ten entries.
10. **Bulk edit.** The table of the dashboard and the full backlog list get row checkboxes and a bar for the chosen
    rows (at most 100): transition, assign, sprint, urgency, parent, points, watch – `POST /v1/tasks/bulk` `{task_ids,
    fields}` answers a result per task (`{task_id, ok, error?}`; a task's own refusal is its result, a failure of the
    hub fails the call) – and labels and custom fields, which the client writes task by task as today. A dialog
    names the changes before they are sent and the results afterwards.
11. **Calm pages** ([E-70](../KONZEPT.md#e-70), C1–C14). A board, a backlog and a timeline are work surfaces, and
    they are calm pages all the same; no route is added to `web/e2e/volume/calm-allow.ts`.

    | Page | Opens with (C14) | Lists on the landing page (C2, C3) | Full list (C4) |
    |---|---|---|---|
    | Board | to do, in progress, completed, points completed of total, days left | each column its first ten cards by rank and "Show all {n}"; with swimlanes each lane is a disclosure, the first non-empty one open (C6); on a phone one column at a time, chosen in a segmented control with counts | `…/board/:column` |
    | Backlog | tasks and points in the backlog, in the next sprint, sprints planned | the active sprint as one line with a link to the board; the next sprint and the backlog with ten rows each; further sprints as disclosures | `…/backlog/all?sprint=` |
    | Timeline | epics open, due in the window, late dependencies | ten epics by rank, children behind a disclosure per epic | `…/timeline/all` |
    | Reports | one key figure per report (five) | no list; a chart opens on the report's own sub-page, which a person opens on purpose | `…/reports/:report` |
    | Projects, Dashboards, Workflows, Automation, runs | their counts | ten rows | `…/all` |
    | Dashboard | – (its gadgets are the figures) | at most 12 gadgets, each a figure, a small chart behind its disclosure or ten rows with "Show all {n}" | the dashboard of tasks with the gadget's filter |

    A board with more columns than fit scrolls inside its own box, marked `data-scroll-ok` with the reason "board
    columns" (C12 allows a box marked on purpose); the document never scrolls sideways. Filters follow C5: the quick
    filters and the search are the three visible controls, the rest is behind "More filters". Names stand instead of
    IDs (C9), statuses are words (C8), times are relative (C7). Dragging works within the shown rows and on the
    full-list sub-pages; a card dropped on a column beyond its tenth row is placed by rank and counted.
12. **One place.** Every route above is added to `web/tests/ui/one-place.test.tsx` as the one place of its view. A
    gadget is the overview level of the saved filter or report it names – its beginning and a link, as a landing
    page's overview is of its sub-page (06-web.md §12.3b) – and a dashboard holds a filter or report once (decision
    D-906-3).
13. **Accessibility.** Semantic lists and buttons for cards and rows, visible focus, names for every icon control,
    the keyboard drag of section 3, live regions for moves and refusals, AA contrast in both themes, targets of at
    least 44 px, `prefers-reduced-motion` respected (no drag or drop animation), no function on hover only.

**Contracts.** `api/me-settings` (`theme`, `shortcuts`); `api/tasks-bulk.*`; `enums/ui-views.json` (the view types of
the new pages for the UI health counters); `changes/WM-04.md`, `changes/WM-23.md`.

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
2. **The hub is the switch.** While `work_management` is off the hub registers the routes of this ADR and answers
   them `404 not_found`, refuses the new fields of `POST /v1/tasks`, `PUT /v1/tasks/{task}/fields` and `PUT
   /v1/me/settings` with `400 request_invalid`, refuses the new event kinds with `kind_not_allowed`, writes no
   automation event and runs none of the jobs. The migrations run in every environment: the tables exist and stay
   empty, the new columns keep their defaults, and the projections are filled from the audit rows, so switching on
   needs no data step.
3. **Clients read it from the hub.** `GET /v1/config` gains `features {work_management: bool}`. The web client hides
   the navigation entries, header actions and routes of this ADR while it is false (a route then shows the not-found
   page); the agent tool's commands end with the sentence that this hub has work management switched off, in
   the way they report a route an older hub does not have (ADR-455 §9). Neither client holds a switch of its own, so nothing is configured per
   device ([E-50](../KONZEPT.md#e-50)).
4. **Tests** run both states: the hub fixture names the environment, and every package tests its routes switched on
   (`local`) and the `404` and the unchanged old behaviour switched off.
5. **Switching on later** is a one-line change of `features.json` in a pull request of its own: `stg` after DEV has
   run the whole feature (package WM-26), `prd` after STG. An environment follows its branch (ADR-758), so the
   release pull requests carry the switch along `develop` → `staging` → `main`.

**Contracts.** `api/config.response.json` (optional `features`); `vectors/environment.json`; `changes/WM-01.md`.

**Alternatives.** *An environment variable per host:* not versioned, set by hand per environment, and invisible in a
review. *A switch per organization at the hub:* a second mechanism beside the one the repository has; an early
access for one organization can be added later as a key of the same file. *Shipping the tables only with the switch:*
a migration cannot depend on an environment (ADR-504).

## 12. Reused and added

**Reused** (existing elements, each with its place at the base commit `b62c766`):

| Element | Place | Reused for |
|---|---|---|
| `PUT /v1/tasks/{task}/fields` and its checks | `src/agent_hub/tasks/routes.py:242`, `src/agent_hub/tasks/fields.py:147` | every new hub field of a task (type, parent, colour, sprint, points, dates, estimates, `status_id`); no second field route |
| task links | `src/agent_hub/tasks/routes.py:251`, `src/agent_hub/tasks/links.py:104` | the dependencies of the timeline, `blockers_completed`, `linkedTasks()` |
| task counts | `src/agent_hub/tasks/routes.py:368` | `by_status` stays the count per category |
| user settings | `src/agent_hub/me/routes.py:358` | `theme`, `shortcuts`, `work_notifications` |
| the configuration route | `src/agent_hub/config_api/routes.py:33` | `features` |
| the environment rule | `src/agent_runner/github/approval_policy.py:285` | its twin in the hub, one vector list |
| the windowed list | `web/src/ui/lists/WindowedList.tsx:169` | every full list and every column sub-page |
| calm building blocks | `web/src/ui/calm/Overview.tsx:52`, `FullListPage.tsx:109`, `FilterBar.tsx:80`, `Disclosure.tsx:94`, `StateLabel.tsx:15`, `TimeLabel.tsx:37`, `NameWithId.tsx:26`, `ResponsiveTable.tsx:66`, `ActionGroup.tsx:47` | every new page; the lozenge extends `StateLabel` |
| the capture form | `web/src/ui/screens/tasks/CaptureForm.tsx:38` | "Create" from everywhere |
| task page parts | `web/src/ui/screens/task/TaskFields.tsx:85`, `TaskCustomFields.tsx:282`, `TaskLinks.tsx:341` | the detail column and the content column |
| the table, the filters, the views bar, the status mark | `web/src/ui/screens/tasks/TableView.tsx:968`, `TicketFilters.tsx:64`, `ViewsBar.tsx:66`, `StatusMark.tsx:74` | bulk edit, the query switch, saved filters, the agent's state beside the lozenge |
| the sheet and the picker | `web/src/ui/responsive/Sheet.tsx:16`, `web/src/ui/lists/Picker.tsx:29` | dialogs on a phone, the parent, sprint and mention pickers, the command palette |
| the shell | `web/src/ui/shell/Nav.tsx:72`, `CategoryNav.tsx:13`, `Header.tsx:41`, `icons.tsx:37` | the tree, the page bar, the header items, the icon pattern |
| charts | `web/src/ui/charts/RangeSwitch.tsx:8` and the uPlot wrapper beside it | the report charts |
| the agent tool's ticket commands | `src/agent_platform/taskviews.py:939`, `tasklinks.py:164`, `taskimport.py:798`, `taskhistory.py:343`, `customfields.py:1027` | the pattern and the shared helpers of the new commands; `task import` gains the new columns |

**Added** (nothing existing does the job): the tables and columns of 02-data-model.md §2.4.6; the routes of
03-api.md §4.18; the event kinds `workflow.profile`, `type.profile`, `topic.work`, `board.profile`, `sprint.profile`,
`filter.profile`, `dashboard.profile`, `automation.profile`, `task.worklog`; the error codes
`transition_not_allowed`, `condition_failed`, `hierarchy_invalid`; the notification kinds of section 9; the actor kind
`automation`; the query grammar with its vectors; `src/agent_hub/features.json`; in the web client the screens of
section 10, `web/src/ui/work/` (lozenge, card, icons, avatar, drag and drop), `web/src/core/work/`,
`web/src/core/query/`, `web/src/core/shortcuts/`; in the agent tool the command groups `workflow`, `type`, `board`,
`sprint`, `backlog`, `timeline`, `report`, `dashboard`, `automation` and the new `task` commands. A drag-and-drop
library (`@dnd-kit/core`, `@dnd-kit/sortable`, MIT) is the one new web dependency, loaded only by the route chunks
of the board, the backlog and the timeline (decision note of WM-06).

## 13. Open decisions of the owner

| ID | Question | Recommendation |
|---|---|---|
| D-906-1 | The word for a topic in the user interface: "Thema / Topic" as today, or "Projekt / Project" as a Jira user expects it? One term for one thing (C10). | "Projekt / Project" everywhere, in one change with WM-18; the data name `topic` stays. Until decided the design above says "project" for the new places and the catalogs keep "Thema / Topic". |
| D-906-2 | Who configures workflows, types, keys, boards and rules: admins of the organization only, or every member (as topics, fields and labels today)? | Admins only; planning (sprints, rank, fields of a task) stays with every member who may write the tasks. |
| D-906-3 | May a dashboard gadget show the first ten rows of a saved filter, as the overview level of that filter (§10 item 12), or only a figure with a link? | Rows as the overview level; it is what a dashboard is for, and the full list keeps its one place. |
| D-906-4 | Dark mode for the whole web client as part of this work (WM-04), or the new pages only? | The whole client: one look, one switch. |
| D-906-5 | A board column shows its first ten cards on the landing page (C3). Is that the reading of E-70 the owner wants for a board? | Yes; the alternative is an explicit exception of the owner for work surfaces, which this design does not assume. |

## Consequences

- A person who knows Jira finds projects, boards, a backlog, sprints, a timeline, reports, dashboards, filters and
  automation at the places and under the names they expect; an agent reaches each through `agent-platform`.
- The hub learns the structure of the work – which status ID, type, parent, sprint, rank, dates, points and time a
  task has, who watches it, and the rules in codes – and no name or text. 04-crypto.md §7 gains these rows.
- Existing tasks, views, imports and clients keep working: a task without a topic or in a topic without an own
  workflow behaves exactly as today.
- The audit rows carry the reports; the projections are rebuilt from them, also for the past.
- Order of the rollout: the hub with the switch off, then the clients; DEV runs everything switched on; STG and
  production follow by the switch.

## Specification and evidence

- 02-data-model.md §2.4.6, 03-api.md §4.18, 04-crypto.md §4.3 and §7, 06-web.md §2.4, §5.7 and §12, 07-testing.md
  §2.6, 10-work-packages.md §9, [agent-parity.md](../agent-parity.md) "Work management",
  [work-management-work-packages.md](../work-management-work-packages.md) (packages, database changes, tests,
  design acceptance).
- Evidence per package: hub tests with a real PostgreSQL, contract tests, web unit tests, end-to-end tests on desktop
  and phone, agent tool tests; the eight acceptance flows of E-74 as end-to-end tests (WM-26).

## Deviation from DESIGN.md

None beyond ADR-001.
