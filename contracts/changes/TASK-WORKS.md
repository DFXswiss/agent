# TASK-WORKS – a task works while anything of it works, and a stop by the model provider has its own reason

[ADR-4581](../../docs/platform/adr/4581-a-task-works-while-anything-of-it-works.md), without a feature switch.
All changes are additive (ADR-027 section 3).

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
- `continues` is true while the attention record of the refused task is of the category `working`, with `retry_at` only for the reason `model_retry`.
