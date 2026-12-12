# E-58 (audit) – contract changes

Rule E-58 of the concept (`docs/platform/KONZEPT.md#e-58`, 2026-12-04): a business figure, state or rule is computed
once, by the hub; the web client and the agent tool show the hub's value.
For the audit (inventory item M11) the time
filter and the handles of agent actors move from the clients into the hub.
Additive for requests; the response field
is required (hub and clients are released together, as for E-46).

## Added

- Contract: `api/org-audit.request.json`, `api/me-audit.request.json`
  - Added: the query parameters `from` and `to` (`common.json#/$defs/time`, each optional): rows at or after `from` and at or before `to`, both inclusive to the millisecond a row's `at` is shown with, applied by the hub in SQL as the half-open period of `agent_hub.audit.period` (`from <= at < to + 1 ms`;
    a malformed one is `400 request_invalid` with its pointer, `from` after `to` is an empty page answered without a query; indexes of hub migration `0084_audit_time_window`)
  - Before: the web client filtered the loaded rows and read up to five pages per load; the agent tool had no time filter
- Contract: `api/objects.json#/$defs/audit_agent`
  - Added: the required fields `handle` (`#<number>` or `#<number>.<agent_path>`) and `main_handle` (`#<number>`), computed by the hub (`agent_hub.audit.agents.handles`)
  - Before: the web client (`mainHandle`/`subagentHandle`) and the agent tool (`agentnames.handle`) built them from `number` and `agent_path`

`number` and `agent_path` stay in `audit_agent` (the place of the agent; the clients read the handles only).

## Fixtures

- `api/org-audit.request/valid/time-window.json`, `api/org-audit.request/invalid/from-not-time.json`,
  `api/me-audit.request/valid/time-window.json`, `api/me-audit.request/invalid/to-without-milliseconds.json`.
- `api/org-audit.response/valid/agent-handles.json`: a main agent, a subagent and a sub-subagent of task 42.
  It is the
  shared fixture of the move: the hub test checks that the hub produces it
  (`tests/platform/hub/mainagents/test_actors.py`), the web client renders it (`web/tests/ui/audit.test.tsx`) and the
  agent tool prints it (`tests/platform/tool/test_mainagents.py`), both with the same texts.
- `api/org-audit.response/valid/agent-actor.json` and `invalid/actor-path-zero.json` carry the handles now;
  `invalid/actor-without-handle.json` (the form before this change) and `invalid/actor-main-handle-of-subagent.json`
  prove that an entry without the hub's handles, or with a subagent's handle as main handle, is refused.
