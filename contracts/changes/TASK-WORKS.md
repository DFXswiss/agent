# TASK-WORKS – a task works while anything of it works, and a stop by the model provider has its own reason

[ADR-4581](../../docs/platform/adr/4581-a-task-works-while-anything-of-it-works.md), without a feature switch.
All changes are additive (ADR-027 section 3).
[TASK-WAITS](TASK-WAITS.md) (ADR-4759) changes parts of it: `working` no longer holds for a start or an operation that only waits, `model_retry` is a reason of the category `blocked` ([ADR-4686](ADR-4686.md)), `model_refused` one of `needs_decision`, and `continues` follows the wait and no longer the category `working`.

## Task row and session row
- New values of `state_reason` of the `task_row` and of the `session_row` (`common.json#/$defs/model_stop_reason`): `model_rate_limit`, `model_overloaded`, `model_server_error`, `model_authentication_failed`, `model_billing_error`.
- On a session row they stand with the state `idle`: the model provider refused the request of the turn that ended.
- On a task row they stand with the state `idle`, and `state_at` is the time of the stop.
- No field is new, and no field changes its type.
- The task state `working` now also holds while a subagent of the task starts or resumes and while an operation of a live session of it is `accepted` or `executing`; the values of `task_state` are unchanged.

## Attention
- New reason `model_refused` of the category `blocked` (`contracts/enums/attention.json`): the model provider refused the request of the task's newest turn, and the platform continues nothing by itself.
- Since [ADR-4686](ADR-4686.md) that reason is of the category `needs_decision`, `model_retry` is of the category `blocked`, and `stop.continues` follows the reason, not the category.
- While the platform continues the turn at a known time, the record stays `working/model_retry` with `wait_until`, as before.
- For 60 seconds after a rate limit, an overload or a server error the record is `working/model_retry` with the end of that time as `wait_until`, until the runner's report of its continuation arrives or the time passes.
- The `since` of a record `blocked/model_refused` is the time of the stop, the `state_at` of its task.
- A client that does not know the reason shows the generic text of its category, as for every added reason.

## Device
- The outbox item `session_transition` to `idle` carries one of the new reasons when the turn ended with a refusal of the model provider.
- A runner before this change sends no reason there; the hub then shows a plain `idle`, as before.
- The runner version rises with a raise of the kind `rule` (`runner_raises/ADR-4581.json`); the hub's minimum does not rise.

## CLI
- `task show` and `task wait` carry the new field `stop`: null, or `{reason, at, retry_at, continues}`.
- `continues` is true while the attention record of the refused task is of the category `working`, or while the hub serves a `retry_at` for the task.
  Since [ADR-4686](ADR-4686.md) it is true for the records `blocked/model_retry` (with a time) and `working/github_wait`, or while the hub serves a `retry_at`.
- `retry_at` is the `wait_until` of a record `model_retry`, and else the `retry_at` of the task.

## Follow-up: the continuation behind another record, and the stop a session row keeps
- New optional field `retry_at` of `api/task-get.response.json`: a time or null.
  It is the earliest future time at which the runner continues a live session of the task by itself, whichever attention record wins: a record `blocked/quota_wait` or a blocking operation outranks `working/model_retry` and carried no time of it.
  The hub's clock decides what is future, and the field counts every session of the task, also beyond the 100 the answer serves.
  A hub before this change sends no such field, and a reader takes its absence as null.
- A session row keeps the stop reason as its `state_reason` through every state between the refused turn and the next one that is reported without a reason of its own: `idle`, `suspended` and `resuming`.
  A state reported with a reason of its own (a pause for model quota, credit or the cost bound, the wake of a resume) names that reason while it lasts.
  A transition to `working` ends the stop, and an end of the session (`stopping`, `stopped`, `failed`) names the reason of the end, or none.
  The rows of `transitions` stay as the runner reported them.
  The `reason` of a paused hosted orchestrator (`api/me-orchestrator-get.response.json`) stays the reason of the pause and never names a stop.
- No field changes its type, and no value is new.

## Follow-up: the refused last turn of the main session, served by the hub
- New optional field `main_stop` of `api/task-get.response.json`: a `model_stop_reason` (`common.json`) or null.
  It is the class of the refusal when the last turn of the task's main session ended because the model provider refused the request, and null otherwise: no main session, one that works, starts or has ended, or one whose last turn was not refused.
  The hub reads it over the whole history of that session: the newest of its `working` transitions and its `idle` ones with a stop decides, while the session is `idle`, `suspended` or `resuming`.
  It does not depend on the `state_reason` of the session row, which names the reason of a pause or of a wake while that lasts, nor on the 100 transitions the answer serves of a session.
  A hub before this change sends no such field; a reader then falls back to the session row and the served transitions.
- The CLI's `task wait` reads the field to know that the main session's own turn was refused and has no final message.
- Fixtures: `task-get.response/valid/main-stop.json`, `valid/main-stop-null.json`, `invalid/main-stop-unknown-class.json`, `invalid/main-stop-not-a-class.json`.
- No existing field changes its type or its meaning.
