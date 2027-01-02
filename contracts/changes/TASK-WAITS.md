# TASK-WAITS – a task that waits is not a task that works

[ADR-4759](../../docs/platform/adr/4759-a-wait-has-a-state-of-its-own.md), without a feature switch.
All changes are additive (ADR-027 section 3).

## Task row
- `task_state` has two new values: `pending` (nothing of the task works now and it goes on by itself) and `unknown` (the hub cannot see whether it works: its device does not answer, or the runner of a test does not report whether the test runs).
- `working` now holds only while the hub knows that a part of the task works: a session in a turn, an operation a machine carries out, or a subagent in a turn.
- New optional field `waits` of the `task_row`: every part of the task that waits or is unknown, the oldest first, at most 20 with the oldest of every cause among them, also while another part works.
  An entry is `{cause, since, until, session_id, operation_id}` (`objects.json#/$defs/task_wait`, `common.json#/$defs/wait_cause`).
- `state_reason` of `pending` and `unknown` is the cause of the oldest wait (`common.json#/$defs/wait_cause`); `model_retry` is named only when nothing else waits.
- `state_at` of `pending` and `unknown` is the beginning of the oldest wait, not the time the hub noticed it.

## Session rows
- New optional field `meaning`: `{kind, cause, since}` (`common.json#/$defs/session_meaning`).
  It stands in the `session_row`, in the sessions of `GET /v1/monitoring/overview`, `GET /v1/tasks/{task}/consumption` and `GET /v1/device/workgroups/{wg}/usage`, and in the tasks involved in a pull request.
  `kind` is `work`, `wait`, `rest`, `end` or `unknown`; a wait and an unknown state the hub derived name their cause and beginning.
- `state` keeps the state the device reported last.
  A client that says whether a session works reads `meaning`.
- `unknown` without a cause: the hub has not derived the session yet, as after the update from an older hub.
- A `session` frame is sent as well when only the meaning changed.

## Attention
- New category `pending` with the causes of a wait as its reasons, and new category `unknown` with the reasons `device_silent` and `test_unreported`.
- The reasons `queued`, `starting` and `github_wait` leave the category `working` and stand in `pending`.
  `model_retry` stays in `blocked`, where [ADR-4686](ADR-4686.md) put it; the task of such a record is `pending` with the reason `model_retry`, and `idle` with the class of its stop once nothing continues the turn.
- `model_refused` moves from `blocked` to `needs_decision`: nothing goes on by itself, so a person decides.
- New reason `confirmation` of `needs_decision`: a `mail.send` or `telegram.send` waits until a person confirms it.
  `ref_kind` is `user`, and `ref_id` and `waits_for` name that person, who need not own the task.
  The same word is the cause of the wait in `waits`, and the task is `pending` while nothing else of it works.
- `wait_until` stands on every record of `pending` whose wait names a time, and on `confirmation` as the end of the hold.
- `agent_state` and `since_kind` have the new words `waits` and `unknown`.
- `overview`, `situation` and `work_state` have the new values `pending` and `unknown`.
- A record written before this change keeps its old reason until the job `attention.recheck` derives it again.
- An open web tab of the release before refuses a record with one of the new words, and with it the list that holds it, until it reloads (ADR-4759 section 7).
  From this release on the web client reads a word it does not know as "Not known".

## Counters
- `attention_summary`: `open_pending` and `open_unknown`.
- `task_counts`: `pending` and `unknown` in `by_overview`, `by_situation` and `by_work_state`, also per person.
- `agent_person`: `pending` and `unknown`.
- `subagents_active` counts only the subagents whose turn runs.
- `active` of the open tasks per person counts only the state `working`, no longer `starting`.

## Start tree (`GET /v1/orgs/{org}/session-starts`)
- `group` of a task and `groups` of a creator keep their four groups and count a task in `pending` or `unknown` as `noagent`: a client of an older release refuses a group it does not know.
- New optional fields `state_group` of a task and `state_groups` of a creator name six groups: `waiting`, `running`, `pending`, `unknown`, `noagent` and `finished`.
  A client reads them where the hub sends them, else the older ones.

## Glance (`GET /v1/tasks/{task}/glance`)
- `state` keeps its four words and says `waiting` for a task in `pending` or `unknown`: an installed web client refuses another word.
- New optional field `state_word`: the same word, with `pending` and `unknown` of their own.
- New optional field `wait`: `{cause, since}` of a task in `pending` or `unknown` from its stored row, else null.

## Outbox of a runner (`operation_transition`)
- New optional field `test_vm` (`waiting` or `running`), only with the state `executing` of a `test.run`: whether the command of a test the runner carries out itself runs in its VM, or the command of the run the operation joined.
- A runner sends it only to a hub with `limits.api` 25, and repeats the item with `running` when the command starts.
- A test without it and without an attempt the hub placed is `unknown` with the cause `test_unreported`.

## Device API
- The rows of `GET /v1/device/tasks/{task}` and `GET /v1/device/workgroups/{wg}/tasks` carry `task_state` and `waits`.
- Their `state` says `scheduling` without a reason for `pending` and `unknown`, because a runner before this change drops a row with a state it does not know.
- The filter `state` of the list accepts the new values and agrees with the shown `state`: `scheduling` also lists the tasks in `pending` and `unknown`.
- The runner version rises with a raise of the kind `rule` (`runner_raises/ADR-4759.json`); the hub's minimum does not rise.

## Platform tools
- `get_context`, `get_task` and `list_tasks` name the task states `pending` and `unknown`; the children of `get_context` and the sessions of `get_task` and `get_usage` carry the optional `meaning`.
- Only a guest with the contract change `ADR-4759` gets them: an older one refuses such an answer, so the runner names `scheduling` and leaves `meaning` out for it.
