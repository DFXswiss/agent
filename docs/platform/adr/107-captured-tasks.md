# ADR-107: Captured tasks – a task is captured like a ticket, assigned and prioritised, and an agent starts only when someone starts it

Status: Accepted (2026-11-26); decision 1 amended by [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md)
(2026-12-05, [E-72](../KONZEPT.md#e-72)): a session counts as its task owner; extended by
[ADR-906](906-work-management.md) (planned): the three status codes stay and become the category of a status of a
workflow, and the one write of the ticket fields keeps its meaning; the package that changes a statement of this ADR
names it in its own pull request.
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): the suggestions for a task's repository are the repositories assigned to its workgroup, no longer those of the connected accounts and the workgroup's list; free input stays

- [KONZEPT](../KONZEPT.md): [E-41](../KONZEPT.md#e-41), [A22](../KONZEPT.md#a-22), [E-04](../KONZEPT.md#e-04), [E-21](../KONZEPT.md#e-21), [E-25](../KONZEPT.md#e-25), [E-26](../KONZEPT.md#e-26)
- Deviates from DESIGN.md: no
- Summary: Captured tasks: a task is captured like a ticket without starting an agent (`task.meta` alone, state `idle`, status `todo`), assigned to a member and a sealed topic (`topic.profile`), prioritised, its status `todo`/`inProgress`/`completed` with closed ⇔ completed; the hub filters IDs and codes, GitHub organisation and repository stay sealed; the agent starts with the first prompt

Implements [E-41](../KONZEPT.md#e-41) with its interpretation [A22](../KONZEPT.md#a-22) ("ich will tasks erfassen
können, analog jira …"), under [E-04](../KONZEPT.md#e-04)/[E-26](../KONZEPT.md#e-26) (the agent tool and its MCP
server can do the same), [E-21](../KONZEPT.md#e-21) (the task overview) and [E-25](../KONZEPT.md#e-25) (exactly what
was ordered).
Builds on the task row and its states (02-data-model.md §2.4), the task overview of KOR-32, the
membership log (members and agent accounts, [ADR-071](071-agent-own-account.md)), the GitHub connections
([ADR-077](077-github-every-repository.md), [ADR-078](078-github-identities.md)), the audit chain and the sealed
`task.meta` event (04-crypto.md §4.3).

## Context
- Every task begins with a prompt and gets its main agent at once (§2 point 5, idea 43).
  There is no way to write down
  "topic xy must be looked at" without starting an agent, nor to say who is responsible, how urgent it is, or which
  GitHub organisation and repository it concerns.
- The hub is zero-knowledge ([ADR-003](003-zero-knowledge-hub.md)): titles, workgroup and member names, pull-request
  addresses ([ADR-084](084-fix-conflicts-by-merge-commit.md)) are sealed; hub columns carry IDs, codes, numbers and
  times only ([ADR-046](046-hub-columns-against-the-visibility-list.md)).
  Changed by rule E-83 (2026-12-14) for the core repositories: the hub keeps the addresses and state of their pull requests in the clear ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)).
- What exists and is reused: the task row with number, title (`task.meta`), state machine with transitions, owner and
  workgroup; `POST /v1/tasks`; `POST /v1/tasks/{task}/prompts`, which already creates a main session when the task
  has none or its last one ended; `POST /v1/tasks/{task}/close`; the task lists with cursor and the overview's merge of
  several workgroups; the member directory (`member.profile`, `member.name`); the GitHub identities and the
  workgroup's repository list; the audit chain; `task.meta` already has an optional sealed `description`.

## Decision

### 1. Data model
`hub.task` gets four columns (migration `0044_captured_tasks`):

| Column | Values | Default |
|---|---|---|
| `status` | `todo`, `inProgress`, `completed` | `inProgress` (existing and agent tasks) |
| `urgency` | `low`, `normal`, `high`, `urgent` | `normal` |
| `assignee_id` | a user of the organization (a person or an agent account), or null | null |
| `topic_id` | a topic of the organization (§3), or null | null |

The migration sets `status = 'completed'` for every closed task and `inProgress` for every other (A22: a running agent
task is inProgress, a closed one completed).
A trigger keeps the one invariant **closed ⇔ completed**: a row written
with `state = 'closed'` gets `status = 'completed'`, a row that leaves `closed` with `status = 'completed'` gets
`inProgress` (so every existing path that closes or reopens a task – the user, the hub, a follow-up prompt – keeps the
status right without knowing it, also the previous hub code on this schema); a check constraint states it.
Partial
indexes `(wg_id, <column>, last_activity_at DESC, id DESC)` bound the filtered lists.

A **captured task** is a task row without any session: state `idle` ("waits for the user", 02-data-model.md §2.4.1),
`main_session_id` null, status `todo`.
It needs no new task state: every reader that knows task states shows it, and
an older web client shows it as an idle task.

### 2. What the hub sees (the question of this package)
The hub filters by **IDs and codes only**; every text stays sealed as before:

| Field | Where | Filter |
|---|---|---|
| status, urgency | `hub.task` (codes) | at the hub |
| person (`assignee_id`) | `hub.task` (user ID, like `owner_id`) | at the hub |
| topic (`topic_id`) | `hub.task` (ID); the name sealed in `topic.profile` (§3) | at the hub |
| title, description | `task.meta` (sealed, as the title today) | title search in the client (KOR-32) |
| GitHub organisation, repository | `task.meta` (sealed: `github_org`, `github_repo`) | in the client, like the title search |

GitHub organisation and repository stay sealed because the hub never held a repository name in clear (the PR index is
an opaque tag, ADR-084); a plaintext column would be the first.
The client already opens every listed row's
`task.meta` for the title, so it filters by organisation and repository at no extra request – with the bounded scan of
the title search ("searched n tasks", "search further", ADR-086).
Amended 2026-12-26 by [ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) section 12: the search goes on by itself while scrolling, without "search further".
An opaque tag per repository was considered and
rejected (E-25): it would change with every key rotation and need its own derivation in three implementations.

### 3. Topics
A topic is an org-scope event of the new kind **`topic.profile`** `{name}` (1–100 characters, one line), header `ref`
= the topic ID (UUIDv7), `wg` and `task` empty, sealed under the organization key like `wg.profile`.
Right
**`org_member`**: every member of the organization writes it (agents with their user's right, E3/E5 as for any user
kind); so a topic is created while capturing, by whoever captures.
Renaming is a newer `topic.profile` with the same
`ref` (the newest wins, as for profiles).
`device_pull: false` – sessions do not need topic names.
The list of an
organization is the newest `topic.profile` per `ref` of its org scope (`GET /v1/scopes/{org}/events?kinds=topic.profile`,
existing route).
The hub accepts a `topic_id` only when a `topic.profile` with that `ref` exists in the task's
organization (`400 request_invalid` with the pointer otherwise).
Topics are not deleted (a task keeps its topic).

### 4. `task.meta` carries the sealed ticket fields
`body_task_meta` gains two optional fields beside `title` and `description`: `github_org` (a GitHub login, `""`
clears) and `github_repo` (`owner/name`, `""` clears; its owner is `github_org` when both are set).
Readers take each
field from the newest `task.meta` that carries it (a device's `task.set_title` writes only `title` and so changes
nothing else).
Clients write the full current set of fields on every change.
Older readers read only `title`.

### 5. Contracts
- **`POST /v1/tasks`** takes `events` with one or two items.
  One item (`task.meta` only) **captures** a task: no
  session, no scheduler decision, no device, state `idle`, status `todo`, answer `{task, session: null, events}`.
  Two
  items (`task.meta`, `prompt`) create a task with its agent exactly as today, status `inProgress`.
  Both take the
  optional `urgency`, `assignee_id`, `topic_id` (`400 request_invalid` with the pointer for a value outside its set,
  a user that is no active member of the organization or a topic the organization does not have); `analysis` needs
  the prompt (`400` with one item).
  A repetition must name the same fields (`409 id_conflict`).
  Audit `task.create` gains
  `captured: true` for a captured task.
- **`PUT /v1/tasks/{task}/fields`** (`task:write`) with at least one of `status`, `urgency`, `assignee_id`,
  `topic_id` (null clears the last two) answers `{task}`; audit **`task.fields`** with the changed values (codes and
  IDs).
  `status: completed` closes the task (the close of `POST /v1/tasks/{task}/close`: live sessions stop, audit
  `task.close`); `todo` or `inProgress` on a closed task reopens it without an agent (state `idle`, a transition by the
  user).
  A status never starts an agent.
- **Starting** a captured task, or assigning it to an agent, is its first prompt: `POST /v1/tasks/{task}/prompts`
  (unchanged route) creates the main session; the hub then sets `todo` → `inProgress`.
  The clients' "Start agent"
  sends the title and description as that prompt (editable).
  The task is the same task – number, fields and history
  stay.
- **`GET /v1/workgroups/{wg}/tasks`** gains the filters `status`, `urgency`, `assignee` (a user ID or `none`) and
  `topic` (a topic ID or `none`), combinable with `state`, `order` and the cursor.
- **`task_row`** carries `status`, `urgency`, `assignee_id` and `topic_id` (absent from an older hub; clients read a
  missing status as derived from the state).
- The device routes and the session tools are unchanged: a session works on its task as before.

### 6. Readers that assumed an agent
A captured task gets the attention record its state gives without any change to the derivation: `done/idle` (rule 6,
task `idle` without a main session) – no agent works on it and nobody is asked.
In the overview of the open tasks
(the start page's three numbers and the dashboard of [ADR-108](108-task-dashboard.md), one rule `OVERVIEW` in
`agent_hub.attention.derive`) it therefore counts under "No agent".
The record is derived when the task is captured,
when its status reopens it, and by the backfill for a task captured before.
The main agents of a person (ADR-095 §5)
count only tasks with a main session – a captured task is no agent.

### 7. Clients
- **Web.**
  The task list of a workgroup and the overview get "Capture task" beside the composer: title, description,
  person (members of the organization, agent accounts included), topic (choose or create), GitHub organisation and
  repository (suggestions from the GitHub identities' accounts and the workgroup's repository list, free input
  allowed), urgency (preset normal).
  The rows show status, urgency, person and topic.
  Both lists filter by person,
  topic, GitHub organisation, repository, urgency and status.
  The task page shows the fields with "Edit", the status
  as a choice, and for a task without an agent "Start agent".
- **Agent tool and MCP (E-04, E-26).**
  `agent-platform task capture`, `task edit`, `task start`, `topic list`, `topic
  create` and the filters of `task list` (`--status --urgency --assignee --topic --github-org --repo`); `task show`
  and `task list` print the fields.
  The MCP server reaches them through `run`/`search` as every command.

## Consequences
- A ticket costs nothing until someone starts it: no session, VM or tokens; it waits as `todo` in the lists.
- Every agent task carries the same fields; existing tasks are `inProgress` or `completed` after the migration.
- The hub learns who is responsible for a task, its topic ID, urgency and status – IDs and codes like owner and state
  today; it learns no topic name, title, description, organisation or repository.
- Filtering by GitHub organisation or repository reads pages in the client (bounded, with the count of searched
  tasks), as the title search does.
- Rollout: the hub first (migration, routes, `topic.profile` in the hub's kind table), then the web client and the
  agent tool.
  Runners need nothing: they never receive `topic.profile` and read only `title` from `task.meta`.

## Specification and evidence
- 02-data-model.md §2.4 (columns, invariant), 03-api.md §4.6 (routes, filters, errors), 04-crypto.md §4.3 (kind,
  right), §7 (hub columns); contracts: `api/tasks-create.request.json`, `api/task-fields-put.*`,
  `api/workgroup-tasks.request.json`, `api/objects.json#task_row`, `common.json` (`task_status`, `task_urgency`),
  `events/topic.profile.json`, `events/objects.json#body_task_meta`, `enums/event-kinds.json`,
  `audit/task.fields.json`, `audit/task.create.json`; `agent-parity.md`.
- Evidence: hub tests (capture, fields, filters, status on start/close/reopen, invariant on old paths, topic and
  assignee checks, attention and main agents skip captured tasks, migration of existing rows); contract tests;
  web unit tests and end-to-end tests on desktop and phone (capture, edit, filter, start); agent tool tests including
  the MCP `run`.

## Alternatives considered
- A separate ticket object beside the task: two lists, two numbers and a hand-over when the agent starts; the task is
  already the unit of §2 point 5.
- A new task state `todo`: every state machine, filter and older client would have to learn it; `idle` without a
  session already means "waits for someone".
- Plaintext topic names, organisations and repositories at the hub: simpler filters, but the first plaintext content
  at the hub.

## Deviation from DESIGN.md
None beyond ADR-001.

## Addendum (2026-12-02): responsible by default

Status: Accepted (2026-12-02).
Decisions of the owner (2026-12-02): a query of tasks or pull requests shows by default
only those the asking person is responsible for, and whoever creates a task is responsible for it unless a person is
named (first); the start page of the web app filters by workgroup and person, shows everything by default, and "only
my tasks" is a choice in the person's profile (second, the same day).
Points 3 and 8 reconcile both: agents, sessions
and the CLI list only their person's work by default, the web app follows the stored view (all by default).
The owner
accepted this reading with the addendum; one setting turns it (point 3).

### Context
- `assignee_id` exists since `0044_captured_tasks` but stays null unless `POST /v1/tasks` names it.
  Only the
  registration of `person.request` (ADR-351) always sets it.
- Every list answers every task of the readable workgroups unless a filter is chosen: `task list`, `task overview`
  (`--mine` filtered by owner, in the client, then; since 2026-12-11 the hub's `mine=1`, point 6 below), `pr list --wg|--task|--org`, the web lists and the start page's counters,
  and the session tool `list_tasks`.
  An orchestrator working from such a list acted on another person's tasks and pull
  requests.

### Decision
1. **The acting person.**
   A request is the person's own (browser session), or comes from an agent of that person
   (ADR-056/ADR-082: the principal is already the user, `agents.store.acting_user`).
   An account of an agent alone
   (ADR-071) has no person behind it and counts as itself.
   A session acts as the agent of its task
   ([E-72](../KONZEPT.md#e-72), ADR-636, which replaces the earlier rule that a session acted for the person of its
   current instruction): it counts as the task owner, and the person of its instruction (`triggered_by`) is named in
   the audit only.
2. **Created means responsible.**
   `POST /v1/tasks` without `assignee_id` stores the acting person as `assignee_id`,
   for a captured task and for a task with an agent alike, so the web, the CLI's `task create` and `task capture`, the
   hosted orchestrator (ADR-320) and every later client get it from the hub, not from each client.
   A named
   `assignee_id` wins.
   `assignee_id: null` stated explicitly keeps the task without a person.
   `person.request` is
   unchanged (it always names the person).
   A repetition of the request compares the stored value with the value the
   first request resolved to (`Ticket.stored`), so a retry stays a replay.
3. **The default of a list, at the hub.**
   The filter `assignee` of `GET /v1/workgroups/{wg}/tasks`,
   `GET /v1/orgs/{org}/tasks/counts`, `GET /v1/orgs/{org}/attention` and `GET /v1/orgs/{org}/attention/summary` (the
   last two get it new) takes a user ID or `none` as before and gains two values the hub resolves itself: `me`, the
   acting person of point 1 (today only the CLI turns `me` into an ID), and `all`, no filter.
   When it is absent, the
   hub applies the default of the caller's kind:
   - **an agent** (the CLI, the hosted orchestrator, the MCP server; a principal of kind `agent`) and a **session**
     (point 5): `me`, the acting person of point 1.
     This keeps orchestrators off the work of others.
   - **a browser session** (the web app): the person's stored view (point 8), `all` while there is none.

   Both defaults are one hub setting, `list_default` with `agent` and `browser` (`me` or `profile`/`all`), so that a
   different decision of the owner is a change of configuration, not of code.
   The default sits at the hub so that tools
   that are already installed and every other path get it without an update.
   Every answer names the filter it
   applied (`"assignee": "me" | "all" | ...`), so that a short list cannot be mistaken for a small workgroup.
   Rights
   do not change: `all` lists exactly what the list showed before.

   The attention list keeps its filter `mine` (owner, or assigned by `person.request`, ADR-351).
   `mine` narrows the
   result of `assignee` further (both apply together), and `needs_decision_mine` of the summary counts within the
   rows `assignee` and `wg` leave.
   With `assignee=all` and no `wg` both answer as today.
4. **Pull requests follow their task.**
   A pull request is the responsibility of the assignee of the task it is linked
   to.
   `GET /v1/workgroups/{wg}/pr-links` gains `assignee` (`me`, `all`, a user ID, `none`) with the same default (a
   join with `hub.task` on `task_id`; the link stays opaque).
   A request that names `task` (the web task page,
   `pr list --task`, also of a CLI installed before this change) applies no `assignee` default and answers
   `"assignee": "all"`, so the pull requests of another person's task stay visible on that task; an `assignee` it
   names still filters.
   The start page reads the links of a workgroup without `task` as the source of its
   pull-request lines (`ensureLinks`, `web/src/core/pulls/links.ts`, cached per workgroup); that read sends
   `assignee=all`, because the cards are already filtered by the attention routes (point 8), and it keeps its answer
   in a store list of its own instead of the workgroup's list `listKey(wg, null)` that the pull-request list
   (`web/src/ui/pulls/LinkList.tsx`) reads with its person filter.
   A pull request a person links in the browser is
   entered into that list as well: `addLink` (`web/src/core/pulls/state.ts`), which today adds a new link to
   `listKey(wg, null)` and the task's list, also adds it to the start page's list of the workgroup (`removeLink`
   already clears every list).
   So a card always shows its pull requests whatever the page's filter or the stored
   view is, neither list overwrites the other, and the cache stays valid when the filter changes.
   A lookup of one
   pull request (`pr show`, `pr link`, `pr unlink`, `pr fix-conflicts`) is no list and is unchanged.
5. **Devices and sessions.**
   `GET /v1/device/workgroups/{wg}/tasks` gains `assignee` and `for` (the person the
   session acts for).
   Without `assignee` and with `for` the hub applies the agent default of point 3 for that person;
   without either it lists all (a device acts for nobody).
   The session tool `list_tasks` gains `assignee` (`me`,
   `all`, a user ID, `none`) and always sends `for` (point 1).
   A process analysis (ADR-097) lists with `all`.
6. **Clients.**
   CLI: `task list` and `task overview` (the dashboard, ADR-108) already take `--assignee <id>|me|none`;
   that option gains `all` and is added to `status --attention`, `status --overview`, `pr list` and the twins of the
   list "By person", `agents people` and `agents list` (`src/agent_platform/mainagents.py`), which also gain `--wg`
   (no second option).
   Without it the hub's agent default applies (point 3) and the answer names it.
   `--mine` (the tasks the person created or
   is assigned to, the hub's filter `mine=1`, contracts/changes/MY-TASKS.md; before: the owner alone, filtered in
   the client) stays a filter of its own, and so does its web counterpart, "My tasks" of the task overview (before:
   the checkbox `tasks.filter.mine`; amended by [ADR-796](796-calm-pages.md): the choice "My tasks" of the filter bar
   of the full list, `?mine=1`).
   Web: the task
   lists, the overview, the start page and the pull-request list show the person filter with "Everyone", "Me",
   "Nobody" and the members; without a choice they show the stored view (point 8).
   That filter is the existing person
   select of `TicketFilters` (`web/src/ui/screens/tasks/TicketFilters.tsx`, today "any", "none" and the members),
   extended by "Me"; the workgroup filter is the existing `tasks.filter.wg` of the task overview
   (`web/src/ui/screens/tasks/OverviewScreen.tsx`), extended to several workgroups.
   Both are reused on the start page
   and the pull-request list, no second control is added.
   The capture form presets the person to the creator.
7. **Existing tasks.**
   Migration `0074_task_assignee_owner` (the next free number of the hub series on develop
   `5718208`, 2026-12-03; the implementing pull request takes the number that is free at its time and renames the
   file when the platform reports a conflict; it also adds the two columns of point 8 and the link columns of point
   9) sets `assignee_id = owner_id` where `assignee_id IS NULL` and the owner is still an active member of the task's
   organization.
   A task of a former member keeps null and shows under "Nobody".
8. **The start page filter and the stored view ([E-50](../KONZEPT.md#e-50)).**
   The start page ("All tasks – n
   open", the situation tiles, "Finished today" and the lists "By situation" / "By person") gets two filters,
   workgroup (one or several of the readable workgroups, across organizations) and person (as point 6).
   They apply to
   everything on the page at once:
   the headline count, every tile, "Finished today" and the list "By situation" come from the same filtered hub
   queries (`wg` and `assignee` on the counts and the attention routes), the list "By person" from the two routes
   below with the same filters.
   For that `wg` becomes repeatable (one or several workgroup IDs
   of the organization, an unreadable one is refused like today) on `GET /v1/orgs/{org}/tasks/counts`, which takes
   one today, and is new on `GET /v1/orgs/{org}/attention` and `GET /v1/orgs/{org}/attention/summary`, which take
   none; the web asks each organization of the chosen workgroups.
   The list "By person" comes from other routes, the
   people with main agents and the main agents of one owner (`GET /v1/orgs/{org}/people/agents`,
   `GET /v1/orgs/{org}/main-agents`, `src/agent_hub/mainagents/routes.py`); both gain the same `wg` (repeatable) and
   `assignee` (its values and the defaults of both caller kinds as point 3, the answer names the applied filter) and
   apply them to the tasks they list, so a group still shows
   the main agents of one owner, but only those whose task lies in the chosen workgroups and has the chosen
   responsible person; a person left without such a task is not listed.
   In the profile a person sets their view
   once:
   `task_view_assignee` (`all` or `me`, default `all`) and `task_view_wgs` (workgroup IDs, empty = all), two new
   columns of `hub.user_settings`, read with `GET /v1/me` (its `settings`) and written with `PUT /v1/me/settings`
   (`user` right; IDs and codes only, nothing sealed is needed).
   The person sets it in a new settings section "Task
   view" (`web/src/ui/settings/sections/task-view/`), the only control this addendum adds: no existing section does
   this job (the sections `language` and `model` write other settings through the same `PUT /v1/me/settings`), and
   the section reuses the person select of `TicketFilters` (limited to "Everyone" and "Me") and the workgroup filter
   `tasks.filter.wg` of point 6 instead of controls of its own.
   The view is the default of every web list on every
   device and browser; a filter chosen on a page changes only that page until it is left.
   A stored workgroup the
   person no longer reads is ignored.
   The view filters, it never widens: rights stay as they are.
9. **`pr list` in one call, in seconds (owner, 2026-12-02: "muss in 10 sekunden erfolgen sowas").**
   Without an
   argument `pr list` answers the open pull requests of the default of point 3 (an agent: its person's) across every
   organization of the user (`--state open|all`, default `open`).
   For each it gives the number and repository, title,
   draft or ready, the task with its state and status, the assignee, and the time of the last push.
   It needs one hub
   request per readable workgroup, sent at the same time, for up to 200 open pull requests each (further pages beyond
   that), and no device or GitHub request:
   - **What the platform records.**
     The link row (`hub.pr_link`, 04-crypto.md section 4.11a) gains `facts`, a sealed
     body `{title, draft, head, head_sha}`; merged or closed is the existing `outcome`/`outcome_at`
     (`0058_task_completion`).
     It also gains, in clear like every time at the hub, `pushed_at` (time of the last push
     to the head branch), `facts_at` (time of the operation the facts come from), `facts_op_id` (that operation's ID),
     `facts_epoch` (the epoch whose key sealed them) and `facts_session_id` (the session whose operation wrote them).
     The runner writes them with the existing `POST /v1/device/pr-links` (`PrLinkRequest`), which gains the optional
     fields `candidates`, `facts_epoch`, `facts_at`, `facts_op_id` and `pushed_at` (no new route).
     A request without
     them behaves exactly as today (`contexts/store.py`: it registers the link and its rules for an existing link of a
     person or of another task stay as they are).
     Facts describe the pull request, not the task, so a request with
     them never changes a link itself: it names the pull request by its tag under every epoch key of the workgroup the
     device holds, newest first (`candidates`, a list of `{epoch, tag, facts}`), each `facts` sealed under the key of
     the current epoch (`facts_epoch`) and bound to that candidate.
     A rotated-away key is never used: an older
     `facts_epoch` is `400 epoch_stale`, the error of a link a person makes under a rotated-away epoch, and on it the
     item stays in the runner's journal and is sealed again under the current key, like a failed GitHub read.
     The hub
     applies the facts of the first candidate whose link exists in the workgroup, whatever task it belongs to and
     whoever made it (this device, another device or a person with `pr link`); the link's task, origin and epoch stay,
     and the answer names the candidate it applied (`epoch`, `tag`).
     Facts change no outcome: merged or closed is still
     reported only by the session that registered the link (`POST /v1/device/pr-outcomes`, unchanged).
     Whether a
     request with facts may register a link is decided by `sealed`: a request with facts that also carries `sealed`
     with the top-level `epoch` and `tag` of its first candidate (the runner sends this only after
     `github.create_pull_request`) registers that link for the operation's task when no candidate exists, and then
     applies the facts; a request with facts without `sealed` (top-level `epoch` and `tag` again the first candidate)
     only applies them where a link exists and otherwise changes nothing.
     So neither a key rotation nor another
     device's link makes a second link of one pull request, and a push by one task to a pull request linked to another
     still records its facts.
     `POST /v1/device/pr-outcomes` keeps reporting merged or closed.
     The runner sends such a request after each
     succeeded operation of the platform that changes them: `github.create_pull_request`,
     `github.update_pull_request`, `github.push`, `github.rebase` and a merge commit pushed to the head branch.
     Since `facts` is one body that each write replaces and these operations know only part of it, the runner then
     reads the pull request once from GitHub (title, draft, head, head SHA; one read per platform operation, never per
     listed pull request) and always writes the whole body; while that read fails the item stays in the journal and
     is tried again.
     The pull requests of a push, a rebase or a merge commit are found by their branch: the runner
     reads the open pull requests of the repository whose head is that branch and sends the facts of each with its
     candidates and without `sealed`, so the hub applies them only where a link exists, and a branch without an open
     pull request writes nothing.
     `pushed_at` is set by `github.push`, `github.rebase` and a pushed merge commit, and by
     `github.create_pull_request` as well, because the branch is usually pushed before the pull request and its link
     exist: there it is the end of the newest succeeded push of the task to that head branch in the runner's journal,
     else the time of the head commit from the GitHub read.
     `facts_at`, and `pushed_at` except at
     `github.create_pull_request`, are the end of the operation as the runner journaled it; neither is ever the hub's
     time of arrival.
     The runner works through its own operation journal exactly as for the links
     (`contexts/prlinks.py`): once, also after a restart.
     The hub orders writes by `(facts_at, facts_op_id)` (UUIDv7, so two operations ending in the same millisecond
     still have an order): it stores a write that is newer than the stored one, and answers an older or equal one
     `200` with `"replayed": true` without changing anything, so the runner takes it as done and a replay of the
     journal never overwrites newer facts (`pushed_at` only moves forward).
   - **How `facts` is sealed (new 04-crypto.md section 4.11b, written by the implementing pull request).**
     Key
     `k_body` (section 4.11a) of `facts_epoch`, the current epoch of the workgroup when the runner writes, with its
     own label so that a facts body can never stand for the link body or the other way round: plaintext = body JSON
     (section 1: UTF-8, sorted keys, non-ASCII allowed) of
     `{"draft":b,"head":"<branch>"|null,"head_sha":"<40 or 64 hex>","title":"<title>"}`, padded with zero bytes to 1024
     bytes so that the lengths of title and branch do not show.
     The body must fit: a branch name longer than 255 UTF-8
     bytes is recorded as `null`, and the runner shortens the title at a character boundary until the encoded body
     fits in 1024 bytes (with a branch of at most 255 bytes a title of several hundred bytes still fits).
     `facts = b64u(nonce12‖AES-256-GCM(k_body, padded, AAD))` with
     `AAD = P‖"pr-link-facts\0"‖wg_id‖"\0"‖facts_epoch‖"\0"‖epoch‖"\0"‖tag‖"\0"‖origin‖"\0"‖facts_at‖"\0"‖facts_op_id`
     (`epoch` and `tag` of the link the facts belong to, `origin` = `device:<facts_session_id>`, all as stored; no
     `task_id`, because the facts belong to the pull request the tag names, whichever task the link has).
     A member
     removed by a rotation therefore cannot read facts written after it, even for a link of an older epoch.
     A reader
     refuses another length, a body that does not open, padding that is not zero bytes or a plaintext that is not
     exactly that body JSON with these four keys, and shows the fields as unknown; so a hub can neither move facts to
     another pull request nor present older facts as newer.
     Implementations `seal_pr_facts`/`open_pr_facts` in `agent_hub.crypto.context` and its runner copy and
     `sealPrFacts`/`openPrFacts` in `web/src/core/crypto/context.ts`, with vectors `pr_link_facts` and `pr_facts_*`
     negatives in `contracts/vectors/context.json`.
   - **Reading.**
     The existing `GET /v1/workgroups/{wg}/pr-links` (`wg:read`, no new route) answers each link with
     `facts`, `pushed_at` and the joined task of point 4 (`task_id`, number, state, status, `assignee_id`).
     Besides
     `assignee` (point 4) it gains the filters `state` (`open`: `outcome` null; `all`: every link) and `order`
     (`pushed`: last push first, links without `pushed_at` last; `created`: newest link first).
     Without them it answers
     as today, every link newest first by `created_at`, so the web task page, the web pull-request list and a CLI
     installed before this change keep their merged and closed links and their order.
     Pages hold up to 200 rows.
     `pr list` sends `state=open` (or `all` with `--state all`) and `order=pushed` itself, asks every readable
     workgroup of the user's organizations at once and merges the answers by the same order.
     The client opens `sealed`
     and `facts` locally with the keys it holds; the assignee is a user, so no client has to know which agent account
     belongs to which person.
     Only a link a device registered gets an `outcome` (`0058_task_completion`); a link a
     person made with `pr link` has none, so with `state=open` it is answered with `"outcome_known": false` and the
     CLI shows its state as unknown (read with `--status`) instead of open.
   - **Live state on request.**
     The fresh GitHub state (mergeable, checks, a push made outside the platform) is read
     through a device only with `--status` (today's default, which makes the list slow, becomes the choice); `pr show`
     keeps it by default.
     The existing `--no-status` stays accepted and changes nothing (it is the default now); the
     guide (`src/agent_platform/guide.md` and its copies) and `agent-parity.md` say so.
   - **Links without facts.**
     Links made before this change, or linked by a person with `pr link`, show the fields as
     unknown until a platform operation touches them.
     Once per device, the runner fills them for the links of the
     succeeded operations still in its journal (with the read from GitHub described above).
     `pr list --status` only
     shows the live state it reads through a device and writes nothing back; the stored facts change only through the
     runner's writes.
   - **Limit.**
     A push or edit made on GitHub directly, not through the platform, appears only with `--status`.
   - **Evidence.**
     A hub test with 500 links in 20 workgroups: one indexed query per workgroup (index on
     `(wg_id, pushed_at DESC)`), all 20 answered in under one second together.
     A CLI test answers `pr list` from one
     recorded hub answer per workgroup and fails on any device or GitHub request.
     The goal of the owner: the whole
     command in under 10 seconds.

### Consequences
- Agents and the CLI see their person's work first; the work of others needs one explicit choice (`--assignee all`).
- The web app shows everything until the person stores "only mine" in the profile, then only that on every device.
- Tasks created without a person before this change become the owner's. A task meant for "anyone" must now be
  created with `assignee_id: null`.
- The counters of the start page follow the stored view (all by default).
- The filters use IDs the hub already holds.
  New in clear at the hub are: `pushed_at`, `facts_at`, `facts_op_id`,
  `facts_epoch` and `facts_session_id` of a link (times, IDs and an epoch, like `outcome_at`), the stored view
  `task_view_assignee` and `task_view_wgs` of a person (a code and workgroup IDs), and `for` on the device's task list
  (the user ID a session acts for).
  Title, draft, branch and head SHA stay sealed (`facts`).
  The implementing pull
  request adds these rows to the list of what the hub sees in plaintext (04-crypto.md section 7, ADR-046).

### Change note (PR-LINKS, 2026-12-07)
Point 4 names the start page's read of every link of a workgroup without `task` (`ensureLinks`) as the source of its
pull-request lines.
That read and its per-task filter are removed by rule E-58 ([KONZEPT](../KONZEPT.md), 2026-12-04):
the hub serves on every task row the number of the task's links and of those without an outcome (`pr_links`,
`pr_open`), and a start-page entry whose row names links reads only its task's own list
(`GET /v1/workgroups/{wg}/pr-links?task=`, which applies no `assignee` default), so it needs no store list of its own;
every link row carries `outcome` and `outcome_at` (contracts/changes/PR-LINKS.md, ADR-084 addendum of the same date).
The rest of point 4 and point 9 are unchanged.

### Amendment (2026-12-07, ADR-608)
Point 9, bullet "Live state on request": since
[ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md) `pr show` shows by default the merge state
the platform keeps for a link (`watch`) while the hub calls it current, and reads a link through a device only when
its state is not current, with `--fresh`, and for a kept `conflict`; since PR-LIST-OPEN (2026-12-12,
contracts/changes/PR-LIST-OPEN.md) `pr list` lists the open links and reads through a device only with `--fresh`,
printing a kept state that is not current as it is with `state_current: false`; a link with an outcome is never
read.
"`pr show` keeps it by default" holds only for those reads.
When point 9 is built, its `--status` is the
read of `--fresh`, which already exists; the rest of point 9 is unchanged.

### Amendment (2026-12-11, ADR-906 §1, work package WM-02)

The three status codes of section 1 stay what they are for every reader and writer - the column `task.status`, the
field `status` of `PUT /v1/tasks/{task}/fields`, the filter `status` of the lists and `by_status` of the counters -
and are, with work management ([ADR-906](906-work-management.md) §1), the **category** of a task's status: a status
is an entry of the workflow of the task's topic, and writing a status code moves the task to the default status of
that category.
Under the built-in default workflow, which every task without a topic and every topic without an own
workflow uses, the statuses are the three categories and every statement of this ADR holds unchanged.
The fields
route of section 5 takes two more fields while the feature `work_management` is on, `status_id` and `resolution_id`
(03-api.md §4.6.7); in a topic with an own workflow a status change can be refused (`409 conflict`).
Closed ⇔
`completed` is unchanged: entering a completed status closes the task, leaving it reopens the task without an agent.
