# WAKE-NOTE – a waiting main session learns that it is woken

Additive change (ADR-027 section 3).
`docs/platform/spec/03-api.md` section 8.1, `docs/platform/spec/05-runner.md`
section 9 "Wake".

- `mcp/objects.json#/$defs/wake_note`: a string of at most 300 characters, the platform's own sentence.
- `mcp/objects.json#/$defs/output_get_operation`: the optional `wake` in the `pending` shape.
  The runner sets it for a
  main session (depth 0) while its own operation is not final, except for an operation of the class `ask` (its answer
  comes as a prompt of the person) and a duplicate whose original still runs (`duplicate_of`: no notice of its own).
- `mcp/objects.json#/$defs/output_get_subagent_result`: the optional `wake` in the shape of a child whose newest turn
  waits or runs, for a main session.
- The sentence says that the session gets a prompt when the operation is final or the subagent's turn ends, so with
  nothing else to do it ends its turn instead of asking again.
  The wake itself is the runner's (`pings.wake`): no new
  rule for sessions, no refusal; a session may still ask as before.
- Fixtures: `fixtures/mcp/tools/get_operation.output/valid/pending-wake.json`,
  `fixtures/mcp/tools/get_subagent_result.output/valid/working-wake.json`,
  `fixtures/mcp/tools/get_operation.output/invalid/wake-on-final.json`.
- Guest: the guest validates the answers of `platform.query` against its bundled contracts.
  The change is recorded as
  `src/agent_guest/contract_changes/WAKE-NOTE.json` and gated by `guest_features.WAKE_NOTE`: a guest without it gets
  the answers without `wake` (`pings.note.noted`).
  The change file also covers commit `78fa3ed25e1f` of develop
  (pull request 846, the default `wait_seconds` of these two tools), which changed `contracts/mcp/objects.json`
  without a change file of its own.

Rollout: runner and guest only; the hub never sees these answers.
An older guest needs nothing (the runner leaves the
field out for it).
