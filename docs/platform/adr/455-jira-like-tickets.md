# ADR-455: Jira-like tickets – history per task, custom fields per topic, labels, links, a table view, saved views and a bulk import

Status: Accepted (2026-12-02); extended by [ADR-906](906-work-management.md) (planned): keys per topic with a hub
number beside the unique text field of §2, the `blocks` link of §4 as the dependency of the timeline, saved filters
with a query beside the saved views of §6, the new fields in the table, the history and the import, and the table's
sorts, group counts and ranges over values the hub holds – the day ranges of §6 among them – evaluated by the hub;
the package that changes a statement of this ADR names it in its own pull request
Amended 2026-12-26 by [ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) section 12: no button "load all" exists; where the content is sealed or the hub has no such order, the table reads the further pages by itself, one request at a time, and says how many it has read.

- [KONZEPT](../KONZEPT.md): [E-41](../KONZEPT.md#e-41), [A22](../KONZEPT.md#a-22), [E-04](../KONZEPT.md#e-04), [E-26](../KONZEPT.md#e-26), [E-21](../KONZEPT.md#e-21), [E-25](../KONZEPT.md#e-25), [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: Captured tasks get what a Jira ticket has: a history per task (who changed which field when, old → new) built from the audit rows the hub already keeps and the signed task events opened in the client;
  custom fields per topic (sealed `topic.fields`, types integer, single choice, multi choice, text, date, yes/no, optionally unique text such as `SEC-NNN`) with sealed values per task (`task.fields`); labels of the organization (`label.profile`); links between tasks (relates to, blocks, duplicates; a hub table of IDs and codes, shown on both tasks);
  a table view of the dashboard with chosen columns, sort and filter per column, inline edit, widths and order; grouping of list and table by topic, label, status, urgency, person or a choice field, with collapsible groups; saved views (`view.profile`, private or shared); and `agent-platform task import` (dry run by default, idempotent on a unique field).
  Texts stay sealed; the hub learns link codes and task IDs only

Extends [ADR-107](107-captured-tasks.md) (captured tasks, `task.meta`, `topic.profile`, `PUT /v1/tasks/{task}/fields`)
and [ADR-108](108-task-dashboard.md) (the dashboard) under [E-41](../KONZEPT.md#e-41) and its interpretation
[A22](../KONZEPT.md#a-22) ("ich will tasks erfassen können, analog jira …"), with the agent tool and its MCP `run`
doing the same ([E-04](../KONZEPT.md#e-04), [E-26](../KONZEPT.md#e-26)) and every setting stored on the hub
([E-50](../KONZEPT.md#e-50)).
The zero-knowledge rules of [ADR-003](003-zero-knowledge-hub.md) and
[ADR-046](046-hub-columns-against-the-visibility-list.md) and the bounded scan of [ADR-086](086-volume-resilience.md)
apply unchanged.

## Context

The owner wants to keep lists that live today as Markdown tables in git repositories as captured tasks: "gleiche
versionierung wie github heute, wer hat wann was geändert; gleiche übersicht wie heute; gleiche flexibilität wie heute
jira bietet für tasks; gleiche UI wie es heute jira bietet für task übersicht".
Such a list has the columns ID (a fixed
key `SEC-NNN`, never reused), Repo, Name (at most 30 characters), Dringlichkeit (an integer 1–10 or empty), Zuständig
(a person), Status (offen / in progress / erledigt) and Aktiv (ja / nein / empty).

What exists and is reused: the task row with status, urgency, person and topic (hub codes and IDs, ADR-107 §1); the
sealed `task.meta` with title, description, GitHub organisation and repository; topics as sealed org-scope
`topic.profile` events; the dashboard's lists, counters, filters and bounded client-side scan (ADR-108, ADR-086); the
audit chain, whose rows already name the actor (person, agent account or device), the time, the task and – for
`task.create`, `task.fields`, `task.close` and `event.append` – the change in codes and IDs; and the org audit route
`GET /v1/orgs/{org}/audit`, which already lets a member read the rows of the workgroups the member reads (filter `task`).

What is missing: a history of one task, fields beyond the four codes, labels, links, a table with columns of one's
choice, views kept centrally, and a way to bring ~200 rows in at once.

## Decision

### 1. History of a task ("Verlauf")

The history is **not a new store**.
It is read from the two sources that already record every change of a task and
joined in the client:

1. **The audit rows of the task** (`GET /v1/orgs/{org}/audit?task=<id>`, existing route and right: an org member reads
   the rows of the workgroups the member reads, so exactly the readers of the task see them; the answer's `actors`
   marks an agent account).
   The client pages to the start (newest first at the hub, at most 20 pages of `LIST_MAX`;
   beyond that it says how far it read) and shows oldest → newest.
   Rows used: `task.create` (created or captured, or
   imported – §7), `task.fields` (status, urgency, person, topic: new value; the old value is the previous one in the
   history), `task.close` and `task.link`/`task.unlink` (§4).
   Who and when of a sealed change come from the signed
   envelope of its event (2), not from an `event.append` row.
   The rows come from the hub's audit chain, which the hub hash-links and signs in its
   checkpoints; an admin verifies the whole chain with `GET /v1/orgs/{org}/audit/verify` (existing, `org:admin`).
   The
   clients take the rows as the hub answers them and do not recompute the chain themselves: that check needs every row
   of the organization, which a member may not read.
   What a row says in codes and IDs is the hub's record; every text
   of the history comes from 2, which each client verifies itself.
   The pages are read with `action=task`, so read
   rows (`read.*`) never use up the bound.
   Status changes the hub makes itself – a prompt that reopens a closed task,
   the first prompt that moves `todo` to `inProgress` – are written as `task.fields` rows with the new `status`, so the
   history shows them like a change by a person.
2. **The task's signed events** `task.meta` and `task.fields` (`GET /v1/scopes/{wg}/events?kinds=task.meta,task.fields&task=<id>`),
   each verified like every event (E1–E9, author signature) and opened with the workgroup key.
   Consecutive bodies are
   compared field by field: title, description, GitHub organisation, repository, every custom field value and the
   labels; the author and the time come from the signed envelope.

So that the first entry carries the initial values, `task.create` audit rows gain the plaintext fields `urgency`,
`assignee_id`, `topic_id` (codes and IDs, as `task.fields` already carries them; written for every new task, captured
or with an agent, so that every history starts with them) and, for an import, `imported: true`.
An
older task without them shows its initial person, topic and urgency as "not recorded".
Every entry shows who (a
person's name from the member directory, an agent account marked "by agent", a device), when, which field, and old →
new; in the web an agent session's row names the person whose instruction it followed when the hub names one (`on_behalf_of`).
A sealed value the reader cannot open (a key it no longer holds), or a `task.fields` body that does not fit the
contract whole, shows as "locked", never as empty; only events of the two kinds are read, whatever else the hub
answers.

Web: a tab "History" on the task page.
Agent tool: `agent-platform task history --task <id>` (the same entries as JSON:
`{at, actor_id, actor_kind, actor, by_agent, field, field_id, old, new, source}`; `actor` is the name of the person,
`field_id` the custom field's ID where the entry concerns one).

### 2. Custom fields per topic

A topic may define fields.
The definitions are the org-scope event kind **`topic.fields`**: header `ref` = the topic ID,
`wg` and `task` empty, author a user, right `org_member`, sealed under the organization key, `device_pull: false` –
exactly like `topic.profile`.
The body is the full set:

```json
{"fields": [{"id": "<uuid>", "name": "Dringlichkeit", "type": "integer", "min": 1, "max": 10},
            {"id": "<uuid>", "name": "ID", "type": "text", "unique": true},
            {"id": "<uuid>", "name": "Aktiv", "type": "bool"},
            {"id": "<uuid>", "name": "Phase", "type": "single", "options": [{"id": "<uuid>", "label": "Analyse"}]}]}
```

- `type` is one of `integer` (optional `min`, `max`), `single` and `multi` (with `options`, each `{id, label,
  archived?}`), `text` (optional `unique`), `date` (`YYYY-MM-DD`) and `bool` (yes/no).
  Names are 1–60 characters on one
  line and unique in the topic (case-insensitive); option labels 1–60 characters; at most 50 fields per topic, 50
  options per field and 400 options in all fields of a topic (the last a client rule), so the largest body stays below
  the ciphertext limit; lengths count characters (code points), not UTF-16 units.
- **One rule of case.**
  Names, option and label names and unique texts are compared trimmed and in lower case by the
  locale-independent rule of each language – the core's `stripped()` and `toLowerCase()` in the web (never JavaScript's
  `trim()`, which removes other characters), `strip()` and `lower()` in the agent tool – never with a locale or a case folding (`casefold()`), so both clients decide alike: `STRASSE` and
  `straße` are different.
  Trimmed are exactly the characters Python's `str.strip()` removes (also U+0085 and
  U+001C–U+001F, never U+FEFF), in both clients.
- **One rule each where the clients could differ** (the agent tool's, in both): a search (the title search and the
  text filters) compares NFKC-normalized texts in the rule of case above; texts sort in that rule by code point, never
  by a locale (the table's sort, the order of groups, labels and views by name, then by ID); a date is `YYYY-MM-DD` of
  the years 0001–9999 and a day the month has; a stored multiple choice that names an option twice still fits, a new
  value names each option once; a range filter takes numbers and days only (a text, an option or a list lies in
  none); a single-choice field groups also while it is archived; a status or urgency the client does not know is
  grouped after the known ones.
- **A body is used only when it is read completely.**
  A newest `topic.fields` or `task.fields` a client cannot read
  completely – a field of a type it does not know, a malformed option, value or label – is treated like a locked one
  and never written over (`definitions_locked`, `fields_locked`), so nothing another or newer client wrote is removed
  silently.
- **Versioned like `topic.profile`:** every change is a newer event with the same `ref`, the newest verified one wins;
  the older events stay and are the history of the definitions.
- **A change never drops values silently.**
  A field or option is never removed: it is marked `archived: true` and
  stays readable (shown as "archived" on tasks that hold a value, offered no more for new values).
  The IDs carry the
  meaning, so renaming a field or option keeps every value.
  A value that no longer fits its definition (a type or a
  range changed) is kept as it is and shown with the hint "does not match the field's definition" until someone
  changes it; the clients refuse to write a new non-fitting value.
- **Values** live in the task-scope event kind **`task.fields`** (workgroup scope, header `wg` = the workgroup, `task`
  = the task, `session` and `ref` empty, author a user, right `wg_write` – the rule of `task.meta`).
  The body is the full
  current set: `{"values": {"<field id>": <value>}, "labels": ["<label id>"]}` with an integer, a string (an option ID, a
  text of at most 500 characters on one line, or a date), an array of option IDs or a boolean per field; a field
  without a value is absent.
  The newest verified `task.fields` of a task wins; writers send the full set every time.
  The values belong to the task, not to the topic: moving a task to another topic keeps them (shown under "fields of
  another topic").
- **Concurrent writers.**
  The hub has no conditional write for sealed events, so the clients narrow the race: right
  before a write they read the newest event of the task (`task.fields`) or of the ref (`topic.fields`, `label.profile`,
  `view.profile`) again and apply only the user's change to it – a value, a label added or removed, a field or option
  added, renamed or archived, merged by ID so that every stored ID stays – and one client writes one task at a time.
  Two writes in the same instant can still overwrite each other; the history shows both.
- **Unique text** (`unique: true`, for keys like `SEC-NNN`): the hub cannot compare sealed values, so the client checks
  before it writes: it scans every task of the topic in the workgroups it reads (hub filter `topic`, bounded scan of
  ADR-086, without a cut-off) and refuses a value another task of the topic holds (case-insensitive, trimmed).
  A task
  moved into another topic keeps its values, so both clients check each of its unique texts against the target topic
  before the move; values that cannot be opened block a move only into a topic with a unique text field.
  Two
  writers at the same second can still collide; both tasks then show the hint "not unique" and the dashboard can filter
  for it.
  The filter "Only not unique" (and `task list|overview --not-unique`) scans every task of the rows' topics in
  the organization's readable workgroups, as the check before a write does; without it, the table marks only loaded
  rows whose value another loaded row holds, so no scan runs without a user action.
  A deterministic tag at the hub was rejected (§ Alternatives).
  **Scope of the check:** "unique within the topic" means unique among the tasks of the topic the writer can read.
  A
  topic belongs to the organization, but a task of it in a workgroup the writer cannot read is invisible to the check
  (the hub cannot compare sealed values), so a writer without access to that workgroup can write the same key, and an
  import by such a writer can create a second task instead of updating the first.
  A key list such as `SEC-NNN` is
  therefore kept in one workgroup (or written only by people who read every workgroup that uses the topic); the import
  and the task page then see every holder.
  **Never reused:** the check compares the values tasks hold now; a key that was changed or cleared is free again for
  the check.
  That a key such as `SEC-012` is never given out a second time stays the convention of the list that
  assigns the keys (the next number is the highest ever given plus one), as before in the Markdown table; the history
  of every task shows each key it ever held, so an earlier holder can always be found.
  A check against every value
  ever held would have to read every `task.fields` event of the topic before each write and was left out (E-25: the
  order asks for uniqueness among the tasks; the numbering is the list's).

Web: the task page shows the fields of the task's topic with "Edit" per field; "Capture task" shows them once a topic
is chosen; the topic's fields are defined in a dialog "Fields of this topic".
Agent tool: `topic field list --org
--topic`, `topic field add --org --topic --name --type [--min --max --option ... --unique]`, `topic field edit --org
--topic --field <id|name> [--name --min --max --add-option --rename-option ID=LABEL --archive-option
--unarchive-option --archive --unarchive --unique --not-unique]`, and `task edit --field "<name>=<value>"` (repeatable; an empty value clears the field) and `task
capture --field`.

### 3. Labels

Labels belong to the organization: org-scope event kind **`label.profile`** `{name, color?, archived?}` (name 1–50
characters on one line, `color` one of a closed list of eight names), header `ref` = the label ID, right `org_member`,
`device_pull: false` – like `topic.profile`.
A task carries several labels in its `task.fields` (`labels`, at most 20).
Filtering by label happens in the client over the opened `task.fields` with the bounded scan, as for the repository.
Agent tool: `label list --org`, `label create --org --name [--color]`, `label edit --org --label --name --color
--archive`, `task edit --label NAME` / `--unlabel NAME`, `task list|overview --label NAME`.

### 4. Links between tasks

A link is plaintext metadata – two task IDs and a code – so it is a **hub table**, which shows it on both tasks without
a scan.
Migration `0082_task_links` creates `hub.task_link (id uuid, org_id, from_task_id, to_task_id, kind, created_by,
created_at)` with `kind` one of `relates`, `blocks`, `duplicates`, one unique index on the unordered pair and the kind
(`task_link_pair`, so a pair holds each kind once in either direction), indexes on `from_task_id` and `to_task_id`
(`task_link_from`, `task_link_to`) and a check
`from_task_id <> to_task_id`.
"Is blocked by" is the other side of `blocks`, "is duplicated by" the other side of
`duplicates`; `relates` reads the same from both sides.

- `POST /v1/tasks/{task}/links` `{link_id, to_task_id, kind, direction?}` (`direction` `out` by default; `in` stores
  the link from `to_task_id` to `task`, so "this task is blocked by X" is written from this task's side).
  Rights: read on
  both tasks and write on either of them; both in the same organization (`404 not_found` for an
  other task the caller cannot read, `400 request_invalid` for the same task or an unknown kind; a repetition with the
  same `link_id` and fields answers the stored link, other fields `409 id_conflict`; the same pair and kind under
  another ID is `409 conflict`).
  Answer `{link}`.
  The rows of both tasks are locked in the order of their IDs while a
  link is created, so the bound below holds under concurrent requests.
- `DELETE /v1/tasks/{task}/links/{link}` (read on the path's task and write on either task of the link, below)
  answers `{link_id}`.
- `blocks` and `duplicates` in both directions between the same two tasks contradict each other: the second is
  `409 conflict`.
- **Error code `conflict`.**
  The existing `id_conflict` means "this ID is taken by other content" – the client repeats
  with the same body or picks another ID – and `already_assigned` means a device or resource is held by someone else.
  Neither says "an equal link exists under another ID": the client must not retry and must show the existing link.
  So
  a code of its own is added, `409 conflict` (an equal object exists; the clients show the existing link).
- `GET /v1/tasks/{task}/links` (`task:read`) answers `{links: [{link_id, from_task_id, to_task_id, kind, created_by,
  created_at, direction}]}` – `direction` `out` or `in` seen from `task` – only links whose other task the caller reads, newest first like every list.
  Since #2825 it also answers their number (`total`) and, for `limit` and `before`, one page with the cursor of the next (`next_before`); without a `limit` it answers all of them.
- Audit `task.link` and `task.unlink`, one row on **each** of the two tasks (detail `{link_id, kind, other_task_id,
  direction}`), so both histories show it.
  A deleted task row deletes its links (`ON DELETE CASCADE`; since rule [E-66](../KONZEPT.md#e-66) the trigger
  `task_link_history` keeps each in `hub.row_history`, and the hub never deletes a task).
  The row on a
  task names the other task's ID also to a reader of this task who cannot read the other one: a task ID is an opaque
  UUID that names no content (ADR-046), the audit rows are the hub's record and stay whole, and the clients show such
  an entry as "a task you cannot read" without the ID.
- `relates` reads the same from both sides, so the reverse pair of an existing `relates` link is the same link
  (`409 conflict`).
  A task holds at most 1000 links; a new link to or from a task that has them is
  `413 quota_exceeded` (`detail.quota.scope` `task`), so `GET /v1/tasks/{task}/links` is never cut (ADR-086).
  A pair
  that is taken is `409 conflict` before the bound is checked, also on a full task: the answer names the existing link,
  never a quota.
  The agent tool then reads the links and names the existing one (`link_id`, `relation`) in its refusal.
- `DELETE` needs read on the path's task and write on either task of the link (`["task:read", "task:write"]` in the
  index).
- A link to a task the reader cannot read is not listed, and its history entry names "a task you cannot read".
- A link note was considered; it would be a sealed text and is left out (E-25: not ordered).

Agent tool: `task link --task --to --kind relates|blocks|blocked-by|duplicates|duplicated-by` (the inverse kinds are
sent with `direction: in`), `task unlink --task --link`, `task links --task`.

### 5. Table view of the dashboard

The dashboard (ADR-108, route `/o/:org/tasks`; amended by [ADR-796](796-calm-pages.md): the full list
`/o/:org/tasks/all` of that landing page) has one view switch "List | Table | Board"; the list stays the default,
and its rows show each task's hub status mark (ADR-108).
The board is a further mode of the same switch.
The table:

- **Rows** are the tasks of the dashboard with its hub filters and paging (unchanged); **columns** are chosen by the
  user: number, title, status, urgency, person, topic, GitHub organisation, repository, labels, workgroup, created, last
  activity, and the custom fields of the chosen topic (the table shows custom fields once a topic filter is set).
- **Sort** by every column, ascending or descending.
  A hub order (activity, created, urgency) is used where it exists;
  every other column sorts the loaded rows in the client and offers "load all" (the bounded scan of ADR-086 with its
  count).
  [ADR-906](906-work-management.md) (invariant 7, work package WM-25) makes a sort over a value the hub holds the hub's;
  the web client sends it once the hub's order of a query part answers within 100 ms (hub-call-inventory `V16`).
- **Filter per column**: codes and IDs go to the hub as today (status, urgency, person, topic); sealed columns (title,
  repository, labels, custom fields) filter the opened values in the client with the bounded scan; an integer or date
  field takes a range, a choice field one or more options, a yes/no field yes, no or empty.
  *Amended by ADR-906 (WM-25a):* while `work_management` is on, the web client sends the ranges of the number, created
  and last activity to the hub as the condition of the query's hub part (the day ranges only while the request names
  the browser's own zone, "Day ranges are local" below).
- **Inline edit** of a cell where the user may write the task (`task:write`): status, urgency, person and topic through
  `PUT /v1/tasks/{task}/fields`, title and repository through a new `task.meta`, custom fields and labels through a new
  `task.fields`; a cell the user may not change is read-only.
- **Column widths, order and display names** are kept in the view (§6: `widths`, `columns`, `titles`); a user renames
  a column's header, for example title to "Name"; the unsaved current table is kept in the screen's state.
- **All loaded rows are shown**: the table renders every loaded row (windowed, never cut), and "load all" reads the
  remaining pages with the count of ADR-086, so a list of a few hundred rows is shown whole.

The seven columns of the list above are the table with a topic "Security" whose fields are `ID` (text, unique),
`Dringlichkeit` (integer 1–10) and `Aktiv` (yes/no), and the columns `ID`, repository (shown as "Repo"), title ("Name"),
`Dringlichkeit`, person ("Zuständig"), status ("Status") and `Aktiv`, saved as a view with those display names.
The
status codes todo/inProgress/completed are shown as Offen/In Arbeit/Erledigt in German (the list's "in progress" is
imported as `inProgress`).
These are the owner's words for the status of a ticket and replace the earlier German
"Angefangen"; the earlier rule that the status must never read like a working agent is kept by the hub's situation word
and status mark of every row (06-web.md §5.1a "Status mark") and the agent state on the task page (the attention
record), which say whether an agent works – the status is the person's bookkeeping; the repository cell shows
`owner/name`, as the repository field holds it.
A 30-character
limit of a name is a convention of that list; the title allows 120, and `task import --title-max 30` reports every
longer title as a warning in the dry run, so the migration keeps the convention visible.

### 5a. Grouping ("Group by")

The list and the table of the dashboard can be grouped by topic, label, status, urgency, person or a single-choice custom
field (of the topic filter).
A one-click button "Group by topic" sits beside the view switch, so that the tasks of one
topic – for example the security holes of the organization – stand as their own group apart from every other task.

- Each group has a header with its name and its count and can be collapsed and expanded; tasks without a value form the
  group "No topic" / "No label" / "No person" / "No value", shown last.
  Status and urgency groups follow their code order
  (todo, inProgress, completed; urgent, high, normal, low), the others are sorted by name.
  A task with several labels is
  in the group of each of its labels.
- Grouped by label or by a custom field, a task whose labels and values are not known has no group of a value: one
  whose newest `task.fields` is locked or not readable completely forms the group "Locked" (key `locked`, both
  clients), and in the web one whose `task.fields` are not read yet forms "Loading …" (key `unknown`; the tool reads
  every one).
  They are shown after the group without a value – "Locked", then "Loading …" – and never stored in a
  view's `collapsed` (a key there is a code, an ID or `none`), so they open expanded.
  The table shows such a task's
  labels and values as "locked" or "Loading …" alike, never "Loading …" for a locked one.
- Grouping happens in the client over the loaded rows (the names are sealed); the count is the count of loaded rows and
  the bounded scan of ADR-086 ("load all", with the count of searched tasks) completes it.
  Inside a group the rows keep
  the order of the list or the table's sort.
- The chosen grouping and the collapsed groups are part of a saved view (§6: `group_by`, `collapsed`).

Agent tool: `task list|overview --group-by topic|label|status|urgency|assignee|field:<name>` answers the rows per group
(`groups: [{key, name, count, rows}]`, the same order); `task view save --group-by … --collapsed KEY` stores them and
`task view apply` groups accordingly.

### 6. Saved views

A view is the org-scope event kind **`view.profile`**: header `ref` = the view ID, right `org_member`, `device_pull:
false`, sealed under the organization key.
Body `{name, shared, mode, filters, columns, sort, widths?, titles?,
group_by?, collapsed?, deleted?}` (`titles` column key → display name) (`group_by` `topic`, `labels`, `status`, `urgency`, `assignee` or `field:<id>`; `collapsed` the
keys of the collapsed groups – a code, an ID or `none`):
`mode` `list`, `table` or `board`; `filters` the dashboard's filters (organization and workgroup IDs, state, overview, status,
urgency, person, topic, GitHub organisation, repository, labels, custom field filters, "not unique", "My tasks" (`mine`: the tasks the reader created or is assigned to, applied by the hub; before 2026-12-11 "only mine", the owner alone in the client),
title search (`search`; the web's search field, its table's title column and the agent tool's `--search` are this one
filter; an older view's `title` is read as the search when the view has no `search`, ignored when it has one, and no
client writes it any more), and the ranges of the table's number, created and last-activity columns as
`number`, `created` and `activity`; the table's workgroup column filter is kept as `workgroups`);
`columns` the ordered column keys (`number`, `title`, …, `field:<id>`); `sort` `{column, direction}`; `widths` column
key → pixels.

An older web client reads the unknown mode `board` as `list`.

- **Owned by its author.**
  The newest verified event of a `ref` by the author of its first event – or by an agent
  account of that same person, which acts with its user's rights (ADR-082) – wins; an event of another member on that
  `ref` is ignored.
  `deleted: true` removes it from the lists.
- **Day ranges are local.**
  A range of `created` or `activity` (and of a date field) names calendar days, and a day is
  the reader's local day, as everywhere else in the dashboard; a shared view with a day range therefore selects by
  each reader's own calendar, so two readers in different time zones can see a task near midnight on different sides
  of a bound.
  Both clients apply the same rule (the agent tool in the time zone of the machine it runs on).
  *Amended by ADR-906 (WM-25a, section 6, invariant 15):* while `work_management` is on, the web client sends these
  ranges as a query only while the request names the browser's own zone - a region's zone the hub takes and has not
  refused -, and the hub evaluates a day in that zone, so the reader's day stays the bound.
  A browser that reports another form (`CET`, for which the request names UTC) or a zone the hub refuses keeps the day
  ranges in the browser, by the day of its own clock, as with the switch off; the counters then do not narrow by them,
  as before for every range the browser applies.
  The agent tool's list follows in WM-25b.
- **Private or shared.**
  `shared: false` lists the view only for its author; `shared: true` for every member of the
  organization, who may apply it or save it as their own.
  Private means "not listed for others": the body is sealed
  under the organization key, so it is hidden from the hub, not from a member who reads the raw events.
  A personal
  credential record sealed under the user's `CK` (ADR-344) was considered and left for later (§ Alternatives).
- Stored on the hub, so the same views are on every device and browser (E-50).

Web: "Views" beside the view switch (save, save as, rename, share, delete, apply).
Agent tool: `task view save --org
--name [--shared] [--mode] [filters…] [--columns …] [--column-title KEY=TEXT] [--sort col:asc|desc]` (with `--view` it
changes a stored view and keeps what is not given – the filters merged per key, the custom field filters per field;
`--clear-filters` starts from none instead), `task view rename`, `task view share [--private]`, `task view list
--org`, `task view apply --org --view <id|name>` (the dashboard with the view's filters, columns and order, as rows of
those columns), `task view delete`.

### 7. Bulk import

`agent-platform task import --wg <wg> --topic <topic> --file <csv|json>` captures tasks in bulk.
It is a client feature
only: every row becomes `POST /v1/tasks` (a captured task, `imported: true`) and, where needed, `PUT /v1/tasks/{task}/fields`
(a status other than `todo`, which closes a completed task as usual), `task.meta` and `task.fields`.

- **Columns**: `title`, `description`, `status` (`todo`/`inProgress`/`completed`, also `offen`, `in progress`,
  `erledigt`, case-insensitive), `urgency`, `assignee` (a user ID, `me` or a member's exact name), `repo` (`owner/name`, or
  `name` with `--repo-owner`), `labels` (names separated by `;`, created when missing with `--create-labels`), and one
  column per custom field of the topic (by its name; yes/no takes `ja/nein/yes/no/true/false`, empty clears).
  The headers of
  such a list are accepted as they are (`Name` → title, `Zuständig` → person, case- and umlaut-insensitive), and `--map
  COLUMN=target` maps any other header.
  An unknown column is an error, unless `--ignore-column` names it.
- A row without a key value while a key field is in effect is an error (`key_empty`); the key's `task.fields` is
  written right after the task is created, so a re-run after a partial failure finds the task instead of creating a
  second one.
  The scan of the topic's tasks runs to the end; if it cannot, nothing is written.
- **Dry run by default**: it checks every row (types, ranges, options, persons, uniqueness within the file and the
  topic) and prints what it would create, update or leave; `--apply` writes.
- **Idempotent on a unique field** (`--key <field name>`, default the topic's only unique text field): a row whose key a
  task of the topic already holds updates that task (only the fields that differ) instead of creating one; re-running
  the same file changes nothing.
- The `imported: true` flag of `POST /v1/tasks` (allowed only with a captured task) is recorded in the audit row of
  `task.create`, so the history shows "imported".
- A header names a custom field by its exact name first; only without one does the umlaut-folded name (`ä` = `ae`)
  match, and two fields that fold alike are `field_ambiguous`.
  A task of the topic without a key (an earlier partial
  run) is claimed by one row only.
- The hub's rate limit (`429`) is waited out: its `retry_after` (at most the cap of the sync backoff), else 6 s; a
  `5xx` waits the sync's own `Backoff`, which a success resets.

A migration of ~220 rows: define the topic's fields (`topic field add` three times), export the Markdown table as CSV,
run `task import` without `--apply`, fix what it reports, run it with `--apply`, and save the table view of §5.

### 8. Zero knowledge

| Data | Where | Who sees it in clear |
|---|---|---|
| field definitions (names, options) | `topic.fields`, sealed (org key) | members |
| field values, labels of a task | `task.fields`, sealed (workgroup key) | readers of the workgroup |
| label names | `label.profile`, sealed (org key) | members |
| view names, filters, columns | `view.profile`, sealed (org key) | members |
| links | `hub.task_link`: task IDs, kind code, user ID, time | the hub (IDs and codes, ADR-046) |
| `imported`, initial urgency/person/topic | audit `task.create` (codes and IDs) | the hub, as the audit action `task.fields` (status, urgency, person and topic codes) today |

Filtering and sorting on sealed values happens in the client with the bounded scan of ADR-086, as for title and
repository today.

### 9. Contracts

- `events/topic.fields.json`, `events/task.fields.json`, `events/label.profile.json`, `events/view.profile.json` and
  their bodies in `events/objects.json`; the four kinds in `events/kinds.json`, `enums/event-kinds.json` and the kind
  lists of `common.json`; the kind tables of the hub, the runner and the web client.
- `api/task-links.{request,response}.json`, `api/task-links-post.{request,response}.json`,
  `api/task-link-delete.{request,response}.json` and `api/objects.json` (`task_link`); `api/INDEX.json` (three routes);
  `audit/task.link.json`, `audit/task.unlink.json`, `audit/read.task.links.json` and the three actions in
  `enums/audit-actions.json`; `audit/task.create.json` (optional `urgency`, `assignee_id`, `topic_id`, `imported`);
  `api/tasks-create.request.json` (optional `imported`).
- `common.json`: `task_link_kind`, `task_link_direction`, the quota scope `task` of `quota_exceeded`;
  `enums/error-codes.json`: the new code `conflict` (§4); `enums/ui-views.json`: the view type `task.history` (§1).
- `changes/TICKETS.md` notes the change.
  Everything is additive: an older client never asks for the new kinds and ignores
  the new audit fields; an older hub refuses the new kinds (`kind_not_allowed`) and the link routes (`404`), and the
  clients then say that the hub does not support it yet.

## Consequences

- A list kept in git becomes a set of captured tasks with the same columns, the same overview as a table and a history
  per row; who changed what and when is the audit chain and the signed events, not a second log.
- The hub learns links between task IDs and, for new tasks, the initial codes – nothing it could not already see in
  the audit action `task.fields` (status, urgency, person and topic codes); the sealed event kind `task.fields` and
  every other text stay sealed.
- Sorting and filtering by a sealed column read pages in the client (bounded, with the count of searched tasks).
- Unique text fields are checked by the clients; a race of two writers is shown, not prevented, and the check covers
  only the workgroups the writer reads (§2), so a key list lives in one workgroup.
- Private views are hidden from other members' lists, not encrypted against them.
- Rollout: the hub first (kinds, migration, routes, audit fields), then the web client and the agent tool.
  Runners need
  nothing: they never receive the new kinds.

## Specification and evidence

- 02-data-model.md §2.4 (`hub.task_link`), 03-api.md §4.6 (link routes, `imported`), 04-crypto.md §4.3 (four kinds),
  06-web.md §5.1a, §5.2b and §5.2d (table, views, fields, history), `agent-parity.md`; contracts as in §9.
- Evidence: hub tests (links: create, repeat, conflict, both directions, readability of the other task, delete, audit on
  both tasks; the four kinds and their rights; `imported` and the initial values in the audit row); contract tests;
  web unit tests (history join, definitions and values, uniqueness, labels, links, table sort, filter and edit, views)
  and end-to-end tests on desktop and phone (history, field editing, table with the seven columns, saved view); agent
  tool tests against the hub double and the real hub, including the MCP `run` and the import (dry run, apply,
  re-run).

## Alternatives considered

- **A history table at the hub**: a second, unverified source beside the audit chain, and it would have to store old
  and new sealed values; the audit rows and the signed events already hold everything.
- **Custom values in `task.meta`**: older clients check `task.meta` with `additionalProperties: false` and would drop
  the title of a task with values; a device's `task.set_title` would also have to carry them.
- **Labels and field values as hub columns**: hub-side filters and counts, but the first plaintext content at the hub.
- **A deterministic tag per unique value at the hub**: a race-free uniqueness check, but it changes with every key
  rotation and reveals equal values (ADR-107 rejected the same for repositories).
- **Private views as a credential record under the user's `CK`** (ADR-344): truly private, but a new credential kind
  with a migration and three implementations for a list of filters; can follow without changing `view.profile`.
- **Links in the sealed fields of one task**: the other task would need a scan to show "is blocked by".

## Deviation from DESIGN.md

None beyond ADR-001.
