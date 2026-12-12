# Failed starts from a checkpoint – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid).
A checkpoint whose restored start failed is
not restored by the task's next start, and never again after two such failures - on every device of the workgroup.

## Device API

Producer: the hub; consumer: the runner.

- `api/device-state.response.json`:
  - top level: optional `restore_reports: true` - this hub reads `restored_object` of a failed `session_transition`
    (below).
    A hub of this change always sends it; a runner sends `restored_object` only to a hub that does.
  - desired session: optional `context_refused {object_id}` instead of `context` - the checkpoint this main session
    must not restore (`agent_hub.contexts.start_failures`).
    A runner of this change takes the reported emergency path
    `restore_failed` at once (workspace from the task's branch, the task's messages) and waits for no checkpoint.
    An
    older runner ignores the field; it gets no `context` for that session, so it does not restore the checkpoint from
    the hub either.
  - Fixtures: `valid/context-refused.json`, `invalid/context-refused-extra-field.json`.

## Outbox

Producer: the runner; consumer: the hub.

- `outbox/objects.json#/$defs/body_session_transition`, variant `failed`: optional `restored_object` (UUID) - the
  checkpoint this failed start (`sandbox_failed`, `agent_start_failed`) had restored before the restored agent ran.
  Only what the runner restored counts at the hub, so a start that took the emergency path or failed before its
  restore never retires a checkpoint.
  An older hub refuses the field, so the runner sends it only when the device
  state names `restore_reports`.
  Roll-out: hub first; until then the rule holds on the device of the failure only.
  Fixtures: `valid/failed-restored-object.json`, `invalid/restored-object-not-failed.json`.

The existing `events/session.status` `details` of the `failed` variant now carries why a start failed (the guest call,
its error code and status, the request fields a `400 request_invalid` named, the checkpoint the start restored, and a
`cause` sentence); the contract itself is unchanged.

No guest contract changes: the guest version stays.
