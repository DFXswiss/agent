# COORDINATOR-STAYS-ON – a session leaves the coordinator on while its task has an open pull request

ADR-027 section 3.
Additive.
Decision: [ADR-1417](../../docs/platform/adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum "A session leaves the mode on".

## Hub
- `enums/error-codes.json` (and `common.json#/$defs/error_code`): `mode_stays_on` (403) of `DELETE /v1/tasks/{task}/modes/{mode}` by an agent that acts as a session, and of `PUT /v1/device/tasks/{task}/modes/{mode}` with `on` false.
  Only for the mode `coordinator`, only while it is on and the task has an open pull request; a person, the person's agent and the hosted orchestrator are never refused.

## Runner
- The operation `task.mode` ends `rights_denied` with a message that starts with `mode_rule=mode_stays_on`; no new operation error code.

## Compatibility
- A new hub with an older runner: the runner maps every `403` of this route to `rights_denied`, so the session is refused, without the text.
- A new runner with an older hub: the hub never sends the code.
