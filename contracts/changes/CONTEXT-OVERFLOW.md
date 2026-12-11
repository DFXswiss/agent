# CONTEXT-OVERFLOW – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid). ADR-064 section 1a: Claude Code's compaction
outside a confirmed turn goes out in the compaction window of the `PreCompact` hook, and a conversation that no longer
fits the model's context window even after compaction ends the session, which the hub starts again with a new
conversation.

## Guest journal

Producer: the guest; consumer: the runner (`src/agent_guest/contract_changes/CONTEXT-OVERFLOW.json`).

- `guest/journal/record.json` `guest.error` codes: `context_overflow` - the provider refused a model request of the
  session because its prompt is too long for the model's context window. It reaches the task as `session.error` (web
  text in `guest-error.*.json`). An older runner records the code only in its log.
- `common.json#/$defs/session_failure_reason` and `enums/session-failure-reasons.json`: `context_overflow` - the guest
  ended the session because a failed turn ended after such a refusal with no finished compaction since. The runner
  takes it from a guest (`GUEST_FAILURES`) and reports it in its `failed` transition.

## Outbox and device API

Producer of the transition: the runner; consumer: the hub. Producer of the device state: the hub; consumer: the runner.

- `outbox/objects.json#/$defs/body_session_transition`, variant `failed`: the reason `context_overflow` (through
  `session_failure_reason`). An older hub refuses that transition; roll-out: hub first.
- `api/device-state.response.json`, desired session `context_refused.reason`: `context_overflow` - the checkpoint's
  own session failed `context_overflow`; the runner starts a new conversation at once (emergency path
  `context_overflow`). An older runner reads an unknown reason as a failed start (`restore_failed`).
- `common.json#/$defs/context_fallback_reason` and `context_reason`: `context_overflow` (audit
  `session.context_fallback`, the session row's `context_reason`; hub migration
  `20261210234751_context_overflow_fallback`).

No API change for the web: the failure reason and the fallback reason are new values of existing fields, with their
texts in `errors.*.json` and `resume.*.json`.
