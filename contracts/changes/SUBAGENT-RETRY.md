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

## A start a restart cut off (2027-01-02)

Additive change (ADR-027 section 3), pull request 5796.
A runner that comes back from a restart fails every child it finds in a start state without a start task with `device_shutdown`.
None of these children ran, and until now none of them got a new attempt: the hub decided an attempt only after `capacity_exhausted` and `stalled`.
Measured on 2027-01-01 after one restart of the runners of seven devices: 81 subagents ended this way, up to 29 on one device.

- The hub plans the next attempt of a child that ended `failed` with `device_shutdown` and never worked, by the rule of every attempt (`agent_hub.sessions.child_retry.planned`): the task is open, the parent has not begun to end, a device could take it, the chain counts towards the limit.
  It plans none for a child the hub had set `stopping`, as the watchdog does for `stalled`.
  The attempt's first transition `requested` and its audit row `session.requested` carry the reason `device_shutdown`.
- New device feature `subagent.retry_reasons`: the runner takes the reasons the hub decides about from the device state and holds the parent's ping of a local child that ended with one of them, before it ever started, until `refused_children` names the decision.
  The hub plans an attempt after `device_shutdown` only for a parent whose device announced it.
  An older runner pings the parent with the child's end at once; for it the end stays the child's end, as before.
- `api/device-state.response.json`, new optional `retry_reasons`: the reasons the hub decides an attempt for, `capacity_exhausted`, `stalled` and `device_shutdown` today.
  Sent only to a device that announced `subagent.retry` and `subagent.retry_reasons`.
  A runner that reads no such field decides as before: it waits for a decision only after `capacity_exhausted` and `stalled`, so an older hub, which lists no decision about a cut-off start, never leaves a parent without its ping.
- `api/device-state.response.json`, `refused_children`: also every child of the device's sessions that its device ended `device_shutdown`, with the attempt or without one.
  Such a child is listed whether it worked or not: a device whose store was wiped ends a child with the same reason without knowing whether it ever started, and its runner waits for the decision.
  A child that worked is always listed without an attempt.
- `mcp/objects.json#/$defs/output_get_subagent_result`: no new field.
  The `cause` of a child whose start a restart cut off says that the platform starts it again as soon as a device has room, or, while the hub's decision is not there, that the hub has not decided yet.
  The second sentence of a failed child the hub does not start again names another device only after `capacity_exhausted` and `stalled`.
- The outbox stores at most one end `failed` with `device_shutdown` per transaction and so at most four per push (`agent_hub.outbox.process.part_of`); the runner's next push brings the others.
  The answers of `POST /v1/device/outbox` keep their form.
- The hub keeps up to 88 announced features (`AGENT-FEATURES-BOUND.md`).
- Fixtures: `fixtures/mcp/tools/get_subagent_result.output/valid/waiting-restart.json`, `fixtures/mcp/tools/get_subagent_result.output/valid/waiting-restart-undecided.json`, `fixtures/api/device-state.response/valid/remote-child-restart.json`, `fixtures/api/device-state.response/invalid/retry-reasons-twice.json`.
- Guest: no change; the answers keep their shape.

Rollout: hub and runner, in either order.
An older runner with this hub gets no attempt after `device_shutdown`; this runner with an older hub pings the parent at once.
The runner version rises by the raise file `PR-5796.json` of the kind `rule`; the minimum stays.
No migration and no feature switch.
