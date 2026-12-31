# TASK-WAITS – a task that waits is not a task that works

[ADR-4759](../../docs/platform/adr/4759-a-wait-has-a-state-of-its-own.md), without a feature switch.
All changes are additive (ADR-027 section 3).

## Task row
- `task_state` has two new values: `pending` (nothing of the task works now and it goes on by itself) and `unknown` (its device does not answer, so the hub cannot see whether it works).
- `working` now holds only while the hub knows that a part of the task works: a session in a turn, an operation a machine carries out, or a subagent in a turn.
- New optional field `waits` of the `task_row`: every part of the task that waits or is unknown, the oldest first, at most 20, also while another part works.
  An entry is `{cause, since, until, session_id, operation_id}` (`objects.json#/$defs/task_wait`, `common.json#/$defs/wait_cause`).
- `state_reason` of `pending` and `unknown` is the cause of the oldest wait (`common.json#/$defs/wait_cause`).
- `state_at` of `pending` and `unknown` is the beginning of the oldest wait, not the time the hub noticed it.

## Session rows
- New optional field `meaning`: `{kind, cause, since}` (`common.json#/$defs/session_meaning`).
  It stands in the `session_row`, in the sessions of `GET /v1/monitoring/overview`, `GET /v1/tasks/{task}/consumption` and `GET /v1/device/workgroups/{wg}/usage`, and in the tasks involved in a pull request.
  `kind` is `work`, `wait`, `rest`, `end` or `unknown`; a wait and a silent device name their cause and beginning.
- `state` keeps the state the device reported last.
  A client that says whether a session works reads `meaning`.
- `unknown` without a cause: the hub has not derived the session yet, as after the update from an older hub.
- A `session` frame is sent as well when only the meaning changed.

## Attention
- New category `pending` with the causes of a wait as its reasons, and new category `unknown` with the reason `device_silent`.
- The reasons `queued`, `starting`, `github_wait` and `model_retry` leave the category `working` and stand in `pending`.
- `model_refused` moves from `blocked` to `needs_decision`: nothing goes on by itself, so a person decides.
- `wait_until` stands on every record of `pending` whose wait names a time.
- `agent_state` and `since_kind` have the new words `waits` and `unknown`.
- `overview`, `situation` and `work_state` have the new values `pending` and `unknown`.
- A record written before this change keeps its old reason until the job `attention.recheck` derives it again.

## Counters
- `attention_summary`: `open_pending` and `open_unknown`.
- `task_counts`: `pending` and `unknown` in `by_overview`, `by_situation` and `by_work_state`, also per person.
- `agent_person`: `pending` and `unknown`.
- `subagents_active` counts only the subagents whose turn runs.
- `active` of the open tasks per person counts only the state `working`, no longer `starting`.
- The group of a waiting task in the start tree is `noagent`: a client of an older release refuses a group it does not know.

## Device API
- The rows of `GET /v1/device/tasks/{task}` and `GET /v1/device/workgroups/{wg}/tasks` carry `task_state` and `waits`.
- Their `state` says `scheduling` without a reason for `pending` and `unknown`, because a runner before this change drops a row with a state it does not know.
- The filter `state` of the list accepts the new values.
- The runner version rises with a raise of the kind `rule` (`runner_raises/ADR-4759.json`); the hub's minimum does not rise.

## Platform tools
- `get_context`, `get_task` and `list_tasks` name the task states `pending` and `unknown`; the children of `get_context` and the sessions of `get_task` and `get_usage` carry the optional `meaning`.
- Only a guest with the contract change `ADR-4759` gets them: an older one refuses such an answer, so the runner names `scheduling` and leaves `meaning` out for it.
