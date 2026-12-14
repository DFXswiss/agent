# WM-16a – Work management: watchers, the notification mechanism with its kinds, and mentions

Additive contract changes (ADR-027 section 3) of work package WM-16a of ADR-906 (section 9): the watchers of a task,
the notification of a change to the watchers, a person's preferences per notification kind, and mentions named to the
hub.
Everything belongs to the feature `work_management` (ADR-906 section 11, `contracts/changes/WM-01.md`): while it
is off the five routes below answer `404 not_found`, the settings carry and take no `work_notifications`, `task_reader`
is not answered, and the hub writes no row of the four kinds.

An older client ignores the new fields and shows a notification of a kind it does not know as it shows any unknown
kind.
An older hub has none of the routes and sends none of the fields.

## Browser API

Producer: the hub; consumers: the web client (work package WM-17) and the agent tool.

- `api/task-watch-put.request.json` / `.response.json` (new, `PUT /v1/tasks/{task}/watch`, `task:read`): `{}` →
  `{task_id, watching: true}`.
  Fixtures: request `valid/basic.json`, `invalid/extra-field.json`; response
  `valid/basic.json`, `invalid/not-watching.json`, `invalid/missing-task.json`.
- `api/task-watch-delete.request.json` / `.response.json` (new, `DELETE /v1/tasks/{task}/watch`, `task:read`): →
  `{task_id, watching: false}`.
  Fixtures: request `valid/basic.json`, `invalid/extra-field.json`; response
  `valid/basic.json`, `invalid/watching.json`, `invalid/missing-watching.json`.
- `api/task-watchers.request.json` / `.response.json` (new, `GET /v1/tasks/{task}/watchers`, `task:read`): query
  `before`, `limit` (the forms of the other lists) → `{watchers, next_before, total}`; `watchers` are at most 200
  `task_watcher`, `total` is the hub's count of the whole list.
  Fixtures: request `valid/basic.json`,
  `valid/page.json`, `invalid/extra-field.json`, `invalid/limit-number.json`; response `valid/basic.json`,
  `valid/empty.json`, `invalid/unknown-source.json`, `invalid/missing-total.json`, `invalid/watcher-with-name.json`.
- `api/task-watchers-post.request.json` / `.response.json` (new, `POST /v1/tasks/{task}/watchers`, `task:write`):
  `{user_id}` → `{task_id, user_id, watching: true}`.
  Fixtures: request `valid/basic.json`,
  `invalid/missing-user.json`, `invalid/user-out-of-form.json`, `invalid/extra-field.json`; response
  `valid/basic.json`, `invalid/missing-user.json`, `invalid/not-watching.json`.
- `api/task-mentions-post.request.json` / `.response.json` (new, `POST /v1/tasks/{task}/mentions`, `task:write`):
  `{event_id, user_ids}` (1 to 20 people) → `{mentioned, skipped}`.
  Fixtures: request `valid/basic.json`,
  `invalid/no-user.json`, `invalid/missing-event.json`, `invalid/too-many-users.json`, `invalid/text.json`; response
  `valid/basic.json`, `valid/nobody.json`, `invalid/missing-skipped.json`, `invalid/names.json`.
- `api/INDEX.json`: the five routes above (owner `WM-16a`).
- `api/objects.json`:
  - new `task_watcher` `{user_id, since, source}`;
  - `task_reader` gains the optional `watching` (boolean: whether the caller watches the task).
    Fixtures:
    `task-get.response/valid/reader.json` and `workgroup-tasks.response/valid/readers.json` carry it,
    `task-get.response/invalid/reader-watching-text.json`;
  - `settings` gains the optional `work_notifications`: one boolean per preference key of the hub's notification
    kinds (`assigned`, `status`, `changed`, `mentioned`; closed – a later package adds the property of its key).
    Fixtures of
    `me-settings-put.response`: `valid/work-notifications.json`, `invalid/work-notifications-without-status.json`,
    `invalid/work-notifications-text.json`;
  - `notification_kind` gains `task.assigned`, `task.status`, `task.changed`, `task.mentioned`;
  - `notification_ref` gains the form `<by>:<what>` of these kinds, and `notification_detail` their three objects
    `{by}`, `{by, fields}` and `{by, event}` (`by` null when no person made the change).
    Fixture
    `notifications-list.response/valid/work-management.json`.
- `api/me-settings-put.request.json`: optional `work_notifications` (at least one of the four keys, each a boolean;
  closed).
  Fixtures:
  `valid/work-notifications.json`, `invalid/work-notifications-empty.json`, `invalid/work-notifications-text.json`,
  `invalid/work-notifications-key-out-of-form.json`.
- `common.json`: new `watch_source` (`manual`, `creator`, `assignee`, `mention`, `rule`); the description of the
  `quota` detail of `quota_exceeded` names the open watchers of a task beside the links of a task (scope `task`).

## Query language

Producer: the hub (`agent_hub/watchers/query_fields.py`); consumers: the agent tool (`agent_platform.queryplan`) and
the web parser of WM-11.
The query parameter `query` exists only while the feature is on (`contracts/changes/WM-10.md`).

- `query/fields.json`: `hub.functions` gains `watchedBy` - a list (`list: true`) of tasks (`result: task`) with one
  argument of the kind `user` (a user ID, or `{fn: "currentUser"}`), no codes, `reader: false`.
  It stands after
  `in` and `not_in` of `task` in the tree `query_tree` of `api/objects.json`, whose schema takes every registered
  function by its form and is not changed.
- `vectors/query/split.json`: six `cases` (a resolved and split query with `currentUser()`, a name and an ID, in a
  hub part beside a client part, the refusal `not_evaluable` of a client part that holds it, and `function_args`
  for a name that is nobody) and nine `values` (after `IN` in the place `task` and in the place `user`, and its
  argument as a person function, a word, an ID, a handle, a function of a time, a list function and a person
  function with an argument).
  No row of `evaluate.json`: no client evaluates it.

The refusals are existing codes: `404 not_found` for a task the caller cannot read, `403 forbidden` for a reader
without `task:write` on the two write routes and for a caller of `PUT` / `DELETE …/watch` who reads the task without
being a member of its workgroup (a support person), `400 request_invalid` with the pointer (`/user_id`: no member who
reads the task; `/event_id`: no text of this task written by the caller; `/work_notifications`: an unknown key or an
empty object; while the feature is off the field is refused like a field the request does not take, pointer `""`),
`413 quota_exceeded` with `detail.quota {scope: task, limit,
used}` for the 201st open watch of a task (the existing scope `task` of the links of a task).

## Audit

- `audit/task.watch.json` `{user_id, source}`, `audit/task.unwatch.json` `{user_id}`, `audit/task.mention.json`
  `{event_id, user_id}` (new actions, group `task`); `audit/read.task.watchers.json` (new read action, empty detail).
  Fixtures: `valid/basic.json` each (`task.watch` also `valid/assignee.json`) with their `invalid/` cases.
- `audit/settings.put.json`: optional `notify_assigned`, `notify_status`, `notify_changed`, `notify_mentioned` – a
  notification preference the request changed, with its new value.
  Fixtures: `valid/notify.json`,
  `invalid/notify-text.json`, `invalid/notify-unknown.json`.
- `enums/audit-actions.json`: the four actions.

## How a later package adds a notification kind

The kinds `task.due` (WM-09), `sprint.state` (WM-07), `task.agent_offer` and `automation.notice` (WM-14) are not in
these contracts.
The package of the data adds its kind to `notification_kind`, the form of its `ref` to
`notification_ref`, its object to `notification_detail`, the property of its preference key to
`settings.work_notifications` and `notify_<key>` to `audit/settings.put.json` – each in its own change file.
The
database check of `hub.notification.kind` admits the four names already (hub migration
`20261211180947_work_watchers`), so such a package writes no migration of that check.

No guest, runner or MCP contract changes: the guest version stays.
