# Sessions compact their context earlier, by choice of the task

Additive, [ADR-5798](../../docs/platform/adr/5798-sessions-compact-their-context-earlier.md).

- `api/tasks-create.request.json`: the new optional `early_compaction` (boolean), the choice of the task; on without it.
  `true` for a task that opens with an orchestrator is refused with `403 forbidden` and `detail.reason` `orchestrator`.
  A repetition of the request names the same choice, else `409 id_conflict`.
- `api/objects.json` `task_row`: the new `compaction` `{chosen, early, tokens, reason}`, always sent.
  `chosen` is the stored choice; the other three say what applies to the task's newest main session.
  The hub stores all four whenever an input changes, so a read derives nothing.
  `reason` is `hosted`, `handling` or `mode` for an orchestrator, `program` for the third agent program, which has no setting, `choice` or `window`, and null while it compacts early.
- `api/objects.json` `agent_combination_row`: the new optional `early_compaction` (boolean), whether the agent program has a setting for it.
  A form that offers the agents reads it there and knows no program by name; a row without it says nothing.
- `api/device-state.response.json`: the new optional `compact_tokens` of a session's entry, left out for a session that does not compact early, and the constant `child_compaction: true`.
  An older runner reads past both.
- `api/device-operations.request.json`: the new optional `child_compaction` (`task`, `on`, `off`) for `subagent.request`; a runner names it only to a hub whose device state says `child_compaction`.
- `api/device-operations.response.json`: the new optional `child_compact_tokens`, only for a registration that named `child_compaction` and for a child that compacts early on this device.
- `ops/objects.json` `params_subagent_request`: the new optional `early_compaction` (boolean), the order's own choice.
- `guest/sessions-create.request.json` `model`: the new optional `compact_tokens`, the window for the first program and the limit for the second, for a guest with the change `src/agent_guest/contract_changes/EARLY-COMPACTION.json`.
  The runner leaves it out for an older guest, which then compacts where the program does by itself.
- `audit/task.create.json`: the new optional `early_compaction`, only when the request named it.
- The hub keeps the choice in `hub.task.early_compaction`, what applies in `hub.task.compaction` and the order of a subagent in `hub.session.early_compaction` (migration `20270102111204_early_compaction`).
- The runner version rises by the raise file `runner_raises/PR-5798.json` of both packages (kind `rule`); the minimum runner version stays.
