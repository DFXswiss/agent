# ORCHESTRATOR-LIFETIME – the hosted orchestrator's main session has no lifetime

Additive contract change of the owner decision of 2026-12-19 (ADR-320 section 4, "No lifetime"; 05-runner.md section
4.3; 03-api.md section 7.1).

## Added

- Contract: `guest/sessions-create.request.json` (`limits`)
  - Added: the optional `runtime_unbounded` (only `true`).
    The runner sends it only for the main session the hub marks `orchestrator_kept` in the device state (the user's
    hosted orchestrator, `agent_hub.agents.hosted.kept_on_suspend`) and only to a guest with the change
    (`agent_runner.sessions.lifetime.LIFETIME`, guest change `src/agent_guest/contract_changes/ORCHESTRATOR-LIFETIME.json`,
    ADR-491).
    The guest then gives the session's unit `RuntimeMaxSec=infinity`.
    `runtime_max_sec` stays required; it still bounds a turn of the piped second program, which has a turn bound of its
    own, and nothing else.
    The guest refuses the field for a subagent (`request_invalid`).

## Older devices

A guest without the change refuses the field (its `limits` are closed), so the runner never sends it there and logs
`lifetime_unsupported`: such a hosted orchestrator keeps the main sessions' 8 h until the golden switch moves it to a
golden with the change.
An older runner never sends the field; every guest keeps the former limits then.

## Fixtures

- `guest/sessions-create.request/valid/runtime-unbounded.json`, `invalid/runtime-unbounded-false.json`.
