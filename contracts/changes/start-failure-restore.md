# Failed starts from a checkpoint – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid). A checkpoint whose restored start failed is
not restored by the task's next start, and never again after two such failures - on every device of the workgroup.

## Device API

Producer: the hub; consumer: the runner.

- `api/device-state.response.json`, desired session: optional `context_refused {object_id}` instead of `context` - the
  checkpoint this main session must not restore (`agent_hub.contexts.start_failures`). A runner of this change takes
  the reported emergency path `restore_failed` at once (workspace from the task's branch, the task's messages) and
  waits for no checkpoint. An older runner ignores the field; it gets no `context` for that session, so it does not
  restore the checkpoint from the hub either. An older hub never sends it. Fixtures: `valid/context-refused.json`,
  `invalid/context-refused-extra-field.json`.

The existing `events/session.status` `details` of the `failed` variant now carries why a start failed (the guest call,
its error code and status, the request fields a `400 request_invalid` named, the checkpoint the start restored, and a
`cause` sentence); the contract itself is unchanged.

No guest contract changes: the guest version stays.
