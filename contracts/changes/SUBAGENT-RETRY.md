# SUBAGENT-RETRY – a subagent refused for capacity is tried again, and its parent learns why

Additive change (ADR-027 section 3).
The owner's order of 2026-12-15: „abgelehnte Kinder auf ein anderes Gerät legen bzw. erneut versuchen, und der Session einen klaren Grund melden“.
`docs/platform/spec/03-api.md` section 8.1, `docs/platform/spec/05-runner.md` section 13.

- `mcp/objects.json#/$defs/subagent_reason`: `{code, detail?}` - the closed reason code (`capacity_exhausted` or another session failure reason) and, for a refusal for capacity, the refused resource (`disk`, `memory`, `turn`, ...).
- `mcp/objects.json#/$defs/output_get_subagent_result`: the optional `reason` and `cause` (one English sentence of at most 512 characters) in the shape of a failed child and in the shape of a child that runs or waits.
  The runner sets them for a failed child whose reason it knows, and for a child that waits because a device refused it for capacity: with the sentence that the platform tries it again on another device once the hub's attempt is listed, and with the sentence that the hub has not decided yet whether another device takes it while the hub's decision is not there (no retry promised).
- `api/device-state.response.json`, `remote_children[]`: the optional `retry_of` (the first child of the chain, the session ID the parent holds), `operation_id` (its `subagent.request`) and `reason` (`error_code`: why the child failed or waits).
  The hub lists them only to a device that announced `subagent.retry`.
- `api/device-state.response.json`, `refused_children`: the children of the device's sessions a device refused for capacity before they worked, listed as long as their parent has not ended, each with `attempt_id` of the hub's next attempt or without one (no attempt follows).
  The hub decides in the refusal's transaction; the parent's device waits on no clock of its own, a refused child not listed yet is one the hub has not received.
  Sent only to a device that announced `subagent.retry`.
- `api/device-state.response.json`, `sessions[]`: the optional `retry_of` of a child placed for a parent on another device, so that device takes the parent's `subagent.instruct` that names the first child of the chain.
- Fixtures: `fixtures/mcp/tools/get_subagent_result.output/valid/failed-reason.json`, `fixtures/mcp/tools/get_subagent_result.output/valid/waiting-retry.json`, `fixtures/mcp/tools/get_subagent_result.output/valid/waiting-undecided.json`, `fixtures/api/device-state.response/valid/remote-child-retry.json`.
- Guest: the guest validates the answers of `platform.query` against its bundled contracts.
  The change is recorded as `src/agent_guest/contract_changes/SUBAGENT-RETRY.json` and gated by `guest_features.SUBAGENT_RETRY`: a guest without it gets the answers without `reason` and `cause`, as before.

Rollout: hub, runner and guest.
The hub retries a refused child only when its parent's device announced `subagent.retry`; for an older runner nothing changes.
A child placed on another device than its parent needs the hub to send `capacity_move` (ADR-631 section 7), which pull request 1284 makes unconditional.
