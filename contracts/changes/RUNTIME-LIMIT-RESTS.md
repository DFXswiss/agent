# RUNTIME-LIMIT-RESTS – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid).
On 2026-12-22 four main sessions failed `agent_exited` when `RuntimeMaxSec=8h` ended their units while they rested between turns, waiting for their subagents (task 01a29fc0).
The failure stopped the subagents and deleted the task's work VM, although nothing of the sessions was lost.
The hub now orders such a session to rest `suspended` at that bound, as after the idle suspend.

## Device state

Producer: the hub; consumer: the runner.

- `api/device-state.response.json` session entry: the new optional `rest_at_limit` (only `true`), on every main session that has a lifetime (not the hosted orchestrator's, which has none).
- An older runner ignores it (runner raise `PR-2143`).

## Guest sessions

Producer: the runner; consumer: the guest (`src/agent_guest/contract_changes/RUNTIME-LIMIT-RESTS.json`).

- `guest/sessions-create.request.json` `limits`: the new optional `rest_at_limit` (only `true`), only for a main session; at depth > 0 the guest refuses the request with `request_invalid`.
- The runner sends it only to a guest with the change (`agent_runner.sessions.lifetime`); an older guest's contract would refuse it, so such a session fails as before.
- Fixtures: `fixtures/guest/sessions-create.request/{valid/rest-at-limit,invalid/rest-at-limit-false}`.
