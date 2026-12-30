# CHILD-REFUSED – the hub names why it refused a subagent.request and what is allowed

The decision is [ADR-4487](../../docs/platform/adr/4487-review-1-runs-the-implementers-agent-program.md).

ADR-027 section 2 (additive, behind a device feature).
Check H4b of the registration refuses a `subagent.request` whose `model_id` the task's agent program does not run.
The answer named the error code alone, so the session read neither the parameter nor the reason.
The closed list of error codes stays as it is, and so does what is allowed.

## Added

- Contract: `api/device-operations.response.json`, the branch of a refusal
  - Added: `child_refused` with `reason`, `agent_program`, `access_kind` and `models`, only for a `subagent.request` that check H4b rejected.
  - `outside_combination` comes with `params_invalid`, `not_offered` with `model_not_allowed`, `implementer_program` with `combination_unavailable`.
  - Only to a device whose runner announced the feature `child.refusal`: the parser of an older runner refuses every field it does not know.
  - Not on a repetition of the registration, which answers the code alone.
- Device feature: `child.refusal` (`agent_runner.sync.ws.FEATURES`, `agent_hub.device.features.CHILD_REFUSAL`): the runner reads `child_refused` of a registration answer.

## Hub

- `agent_hub.operations.child_refusal` builds the field where H4b refuses, from the lists the check judged by.
- The refusal of a model runs no new statement.

## Runner

- `register.Decision.child_refused` from the answer; the field only with a rejection and the code of its reason.
- `pipeline._refusal` answers the sentence of `operations.child_refusal.message` and the pointer `/params/model_id`.
- Without the field a `params_invalid` of a `subagent.request` names the parameter and the reason, but no list (`child_refusal.NEUTRAL`).

## Fixtures

- `api/device-operations.response/valid/child-refused.json` and `invalid/child-refused-unknown.json`.

## Compatibility

- An older runner with this hub: it announces no `child.refusal`, so the hub names the code alone, as before.
- This runner with an older hub: the hub names the code alone, and the runner names the parameter and the reason.
- The runner version rises by the raise file `runner_raises/PR-4487.json`, kind `rule`; `MINIMUM` stays.
- The largest announcement is 73 tokens, within the bound of 80 (`agent_hub.device.features.MAX_FEATURES`).
