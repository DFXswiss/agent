# ORCHESTRATOR-RESTORE-GATE – no prompt before the hosted orchestrator's tools are restored

Additive contract change (ADR-320 section 4, "No prompt before the restore"; 05-runner.md section 17.7).

## Added

- Contract: `api/device-state.response.json` (`sessions`)
  - Added: the optional `orchestrator_gate` `{hold_s, since}`.
    The hub sends it only for the main session of a hosted orchestrator whose newest agent is active (`hold_s` 180) or
    was revoked because its claim is lost (`hold_s` 0), `agent_hub.agents.hosted.prompt_gate`.
    The runner holds every prompt of that session while its present VM serves no confirmed claim, at most `hold_s`
    seconds (`agent_runner.orchestrator.gate`).
- Contract: `api/me-orchestrator-get.response.json` (`status.reason`)
  - Added: the value `claim_lost` of the phase `connecting`; the field was an open string before.
    `status.since` of `claim_missing` and `claim_lost` is the time the claim was first reported missing.

## Older devices

An older runner reads past the field and hands prompts over as before.
A hub without the field gives no hold.
A guest without the change `ORCHESTRATOR-RESTORE-GATE` takes no import while its session waits for its first prompt, so
the runner holds nothing for a session on such a guest.

## Fixtures

- `api/device-state.response/valid/orchestrator-gate.json`, `invalid/orchestrator-gate-without-since.json`.
