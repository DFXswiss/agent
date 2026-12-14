# WM-16b – Work management: time logging and estimates

Additive contract changes (ADR-027 section 3) of work package WM-16b of ADR-906 (section 9): the work logs of a task -
logged, edited by a log that replaces one, voided, never changed or deleted -, the sealed note of a log, the original
and remaining estimate, and the time sums of a task and its children.
Everything belongs to the feature
`work_management` (`contracts/changes/WM-01.md`): while it is off the three routes answer `404 not_found` like an
unknown path, the two new fields of `PUT /v1/tasks/{task}/fields` are `400 request_invalid` at their pointer, the event
kind `task.worklog` is refused like a kind the hub does not have, a task row carries no `time` and an answer no
`reader`.

An older client ignores the new fields and never writes an estimate or a log.
An older hub has none of the routes and
sends none of the fields.
New refusals reach only a request that names a new route or field, and they use existing
codes (`400 request_invalid`, `403 forbidden`, `404 not_found`, `409 conflict` with the new `detail.reason` `voided`,
`409 id_conflict`, `413 quota_exceeded`).

## Endpoints (`api/INDEX.json`, owner `WM-16b`)

| Endpoint | Name | Right |
|---|---|---|
| `GET /v1/tasks/{task}/worklogs` | `task-worklogs` | task:read |
| `POST /v1/tasks/{task}/worklogs` | `task-worklog-post` | task:write |
| `POST /v1/tasks/{task}/worklogs/{worklog}/void` | `task-worklog-void` | task:write |

- `api/task-worklogs.request.json` / `.response.json`: query `before`, `limit` → `{worklogs, next_before, time}`, at most
  200 `work_log`.
  Fixtures: request `valid/basic.json`, `valid/page.json`, `invalid/extra-field.json`,
  `invalid/limit-number.json`; response `valid/basic.json`, `valid/empty.json`, `invalid/missing-time.json`,
  `invalid/log-with-note.json`, `invalid/log-too-short.json`.
- `api/task-worklog-post.request.json` / `.response.json`: `{worklog_id, started_at, seconds, user_id?, adjust?,
  remaining_seconds?, replaces_id?}` → `{worklog, time}`.
  Fixtures: request `valid/basic.json`, `valid/edit.json`,
  `valid/longest.json`, `invalid/missing-seconds.json`, `invalid/zero-seconds.json`, `invalid/negative-seconds.json`,
  `invalid/over-a-week.json`, `invalid/fraction.json`, `invalid/adjust-unknown.json`,
  `invalid/remaining-too-large.json`, `invalid/started-out-of-form.json`, `invalid/note.json`; response
  `valid/basic.json`, `invalid/missing-time.json`, `invalid/spent-negative.json`.
- `api/task-worklog-void.request.json` / `.response.json`: `{remaining_seconds?}` → `{worklog, time}`.
  Fixtures:
  request `valid/basic.json`, `valid/remaining.json`, `invalid/remaining-negative.json`, `invalid/extra-field.json`;
  response `valid/basic.json`, `invalid/missing-worklog.json`.
- `api/task-fields-put.request.json` gains `estimate_seconds` and `remaining_seconds` (an `estimate_seconds` of
  `common.json` or null).
  Fixtures `valid/estimates.json`, `invalid/estimate-too-large.json`,
  `invalid/estimate-negative.json`, `invalid/estimate-text.json`.

## Objects (`api/objects.json`)

- New: `work_log` `{worklog_id, user_id, started_at, seconds, created_at, created_by, voided_at, voided_by,
  replaces_id}`; `task_time` `{original, remaining, spent}` (the two estimates or null, the sum of the live logs, at
  most 2000 × 604800); `task_time_sums` `{original, remaining, spent}` (sums, at most 2^53 - 1).
- `task_row` gains `time` (a `task_time`, only while the hub serves work management); `task_reader` gains
  `time_children` and `time_total` (each a `task_time_sums`).

## Common (`common.json`)

- New: `estimate_seconds` (0 to 999999999, the one bound of every writer: `agent_hub.worklogs.store.ESTIMATE_MAX`, the
  CHECKs, the route and the agent tool), `work_seconds` (60 to 604800), `worklog_adjust` (`auto`, `set`, `leave`).
- `detail.reason` gains `voided`; the description of the `quota` detail names the live work logs of a task (scope
  `task`, in logs).

## Events (`events/`)

- `task.worklog` (`body_task_worklog`: `{note}`, 1 to 500 characters), workgroup scope, authored by a user with write
  access to the workgroup, header `task` the task and `ref` the work log's ID; entered in `enums/event-kinds.json`,
  `events/kinds.json`, the vectors `vectors/log-events.json` (`matrix`) and `vectors/features/kinds.json`
  (`kind_features`, and `resync.on`), and in the kind tables of the hub, the runner and the web client and in
  `OTHER_KINDS` of `web/src/core/store/focus.ts`.
  Not pulled by a device.
  Fixtures `valid/basic.json`,
  `valid/longest.json`, `invalid/empty-note.json`, `invalid/too-long.json`, `invalid/seconds.json`,
  `invalid/missing-note.json`.

## Audit (`audit/`, `enums/audit-actions.json`)

- New: `task.worklog` `{worklog_id, user_id, started_at, seconds, replaces_id?, replaced_seconds?, remaining_before,
  remaining_after}`, `task.worklog_void` `{worklog_id, user_id, seconds, remaining_before, remaining_after}` (group
  `task`), `read.task.worklogs` (group `read`, empty detail).
  Fixtures `valid/` and `invalid/` of each.
- `task.fields` gains `estimate_seconds` and `remaining_seconds`.
  Fixtures `valid/estimates.json`,
  `invalid/estimate-text.json`.

## Query (`query/fields.json`)

- Hub fields `original_estimate` (alias `originalestimate`), `remaining_estimate` (alias `remainingestimate`) - numbers
  of seconds, empty without an estimate, the list ordered by them - and `time_spent` (alias `timespent`; never empty,
  derived from the live logs, no order).
  The rows carry all three (`time.original`, `time.remaining`, `time.spent`).

No guest, runner or MCP contract changes: the guest version stays.
