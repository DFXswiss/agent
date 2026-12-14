# TICKETS – Jira-like tickets on captured tasks

Additive contract changes (ADR-027 section 3) for captured tasks (ADR-107) and the task dashboard (ADR-108): a
per-task history, custom fields per topic, labels, links between tasks, a table view and saved views, and a bulk
import ([ADR-455](../../docs/platform/adr/455-jira-like-tickets.md)).
Texts stay sealed (ADR-003, ADR-046); hub
columns carry only IDs, codes, numbers and times.

An older client never asks for the new kinds or routes and ignores the new audit fields; an older hub refuses the new
kinds (`kind_not_allowed`) and the link routes (`404`), and the clients then say that the hub does not support it yet.

## Event kinds

- `events/topic.fields.json`, `events/label.profile.json`, `events/view.profile.json`: org scope, author a user,
  right `org_member`, header `wg` and `task` empty, `ref` a UUIDv7 (the topic, the label, the view), `device_pull`
  false – exactly like `topic.profile`.
  `events/task.fields.json`: workgroup scope, author a user, right `wg_write`,
  header `wg` = the scope, `task` set, `session` and `ref` empty – the rule of a user's `task.meta`; `device_pull`
  false (runners never receive the four kinds).
- The four kinds in `events/kinds.json`, `enums/event-kinds.json`, both kind lists of `common.json`
  (`event_kind`, `event_header_other.kind`) and `vectors/log-events.json` (the matrix, generated).
- Bodies in `events/objects.json`:
  - `body_topic_fields {fields}`: at most 50 fields, each one of `ticket_field_integer {id, name, type: integer, min?,
    max?, archived?}`, `ticket_field_choice {id, name, type: single|multi, options, archived?}` (at most 50 options
    `{id, label, archived?}`; at most 400 options in all fields together, a client rule), `ticket_field_text {id, name, type: text, unique?, archived?}` and `ticket_field_plain
    {id, name, type: date|bool, archived?}`.
    Names 1-60 characters on one line, labels 1-60; integers within
    ±(2^53 - 1).
    Unique names (case-insensitive), unique IDs and `min <= max` are checked by the clients.
    The bounds keep the
    largest body below `max_ct_bytes` (TICKETS decision 2).
  - `body_task_fields {values, labels}`: `values` field ID → integer, string (an option ID, a text of 1-500
    characters on one line, or a date `YYYY-MM-DD`), array of option IDs (at most 50) or boolean; at most 50 values;
    `labels` at most 20 label IDs.
    Both required (the full set every time).
  - `body_label_profile {name, color?, archived?}`: name 1-50 characters on one line, `color` one of `gray`, `red`,
    `orange`, `yellow`, `green`, `blue`, `purple`, `pink` (`label_color`).
  - `body_view_profile {name, shared, mode, filters, columns, sort, widths?, titles?, group_by?, collapsed?,
    deleted?}`: name 1-100 characters on one
    line; `mode` `list`, `table` or `board`; an older web client reads `board` as `list`, and an older agent tool keeps
    the newest body it can read: it leaves out a view whose only body is `board`, while a view with an earlier readable
    `list` or `table` body stays listed as that older body with `locked: true` (`taskviews.py:156,203-207`);
    `columns` at most 100 column keys (`view_column`: `number`, `title`, `status`,
    `urgency`, `assignee`, `topic`, `github_org`, `github_repo`, `labels`, `workgroup`, `created`, `activity`,
    `field:<field ID>`); `sort {column, direction: asc|desc}`; `widths` column key → 20-2000 pixels;
    `filters` (`view_filters`, every key optional): `orgs`, `workgroups` (ID lists), `state`, `overview` (the three
    overviews of the open tasks `working`, `waiting`, `no_agent` – the hub's query `overview` – or one of the finer
    situations of the start page `answer`, `person`, `merge`, `decision`, `stuck`, `paused`, `result`, `todo` – the
    hub's query `situation`, HOT-53; the web's dashboard filters by situations, the tool by either), `status`,
    `urgency`, `assignee` and `topic` (an ID or `none`), `github_org`, `github_repo`, `labels` (every one of them),
    `fields` (field ID → `view_field_filter {min?, max?, from?, to?, options?, bool?: yes|no|empty, text?}`, at
    least one key; at most 20 of them; `options` 1-50 IDs, `text` 1-200 characters), `mine`, `search` (1-200 characters).
    `view_filters` also takes `title` (the
    title column's filter of an earlier version, 1-200 characters: read as the search only when `search` is not set,
    ignored beside it; no client writes it any more), `not_unique` (`true` only: tasks whose unique value is held twice) and
    three ranges, each with at least one key and both bounds included: `number` (`view_number_range {min?, max?}`,
    task numbers 1 to 2^53 - 1), `created` and `activity` (`view_date_range {from?, to?}`, days `YYYY-MM-DD`).
    Keys of the body itself: `titles` maps a column key to the name the table shows (1-60 characters, at most 100
    entries); the optional grouping (ADR-455 section 5a) `group_by` (`view_group_by`: `topic`, `labels`, `status`,
    `urgency`, `assignee` or `field:<field ID>`) and `collapsed` (at most 200 `view_group_key`s: a status or urgency
    code, a UUID or `none`).

## Links between tasks

- `common.json`: `task_link_kind` (`relates`, `blocks`, `duplicates`), `task_link_direction` (`out`, `in`).
- `api/objects.json` `task_link {link_id, from_task_id, to_task_id, kind, created_by, created_at, direction}`.
- `api/INDEX.json` (owner `TICKETS`, section 4.6):
  - `POST /v1/tasks/{task}/links` (rights `task:read`, `task:write`): `api/task-links-post.{request,response}.json`, request
    `{link_id, to_task_id, kind, direction?}` (`direction` `in`: stored from `to_task_id` to the route's task),
    answer `{link}`; rights `task:read` on both tasks and `task:write` on either.
    `409 conflict` also for the reverse
    pair of every kind (`relates` reads the same both ways, mutual `blocks`/`duplicates` contradict); a task
    holds at most 1000 links (`413 quota_exceeded`, `detail.quota.scope` gains `task` in `common.json`).
  - `GET /v1/tasks/{task}/links` (`task:read`, read resource `task.links`): `api/task-links.{request,response}.json`,
    answer `{links}` (newest first: `created_at`, then `link_id`, both descending; only links whose other task the caller reads, at most 1000).
  - `DELETE /v1/tasks/{task}/links/{link}` (rights `task:read`, `task:write`: read on the path's task, write on
    either task of the link):
    `api/task-link-delete.{request,response}.json`, answer `{link_id}`.
- Audit `audit/task.link.json`, `audit/task.unlink.json` `{link_id, kind, other_task_id, direction}` (one row on each
  of the two tasks), `audit/read.task.links.json`; the three actions in `enums/audit-actions.json`.

## Captured tasks

- `api/tasks-create.request.json`: optional `imported` (boolean; only with one event item, else
  `400 request_invalid` with the pointer `/imported`; a repetition names the same value, else `409 id_conflict`).
- `audit/task.create.json`: optional `imported` (`true` only) and the initial `urgency`, `assignee_id`, `topic_id`
  (codes and IDs, null without a person or topic), written for every new task; older rows lack them.

## UI health report

- `enums/ui-views.json`: the view type `task.history` (the History tab of the task page, ADR-455 section 1) after
  `task.whiteboard`, pattern `/o/:org/t/:task#history`; the hub's copy `agent_hub.telemetry.views.VIEWS` follows.
