# CONTEXT-OVERFLOW – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid).
ADR-064 section 1a: Claude Code's compaction
outside a confirmed turn goes out in the compaction window of the `PreCompact` hook; the device only reports the facts
of a conversation that no longer fits, and the hub ends such a session and starts it again with a new conversation.

## Guest journal

Producer: the guest; consumer: the runner (`src/agent_guest/contract_changes/CONTEXT-OVERFLOW.json`).

- `guest/journal/record.json` `guest.error` codes: `context_overflow` - the provider refused a model request of the
  session because its prompt is too long for the model's context window.
  It reaches the task as `session.error` (web
  text in `guest-error.*.json`).
  An older runner records the code only in its log.
- `guest/journal/record.json` `usage`: the new optional `context_answered` (`true` only) - the session's first accepted
  request of the agent's own loop (it carries tools, outside the compaction window) since the guest's API process
  started and since the session's last `context_overflow`: the conversation fit again.
  An older runner ignores it.
  Fixtures: `fixtures/guest/journal/usage/{valid/context-answered,invalid/context-answered-false}`.
- Added 2027-01-02: `guest/journal/record.json` `session.state`: the new optional `conversation_renewed` (`true` only, guest change `src/agent_guest/contract_changes/CONVERSATION-RENEWED.json`) beside `claude_session_id` - a person began this conversation in the terminal.
  The record repeats the state the session has and is no transition.
  An older runner ignores the field.
  Fixtures: `fixtures/guest/journal/session.state/{valid/conversation-renewed,invalid/conversation-renewed-false}`.
- `common.json#/$defs/session_failure_reason`, which the guest contracts reference: the new value below.
  The guest
  never reports it.

## Outbox

Producer: the runner; consumer: the hub.

- `outbox/objects.json#/$defs/body_audit` and `enums/outbox-audit-actions.json`, `enums/audit-actions.json`
  (group `runner`), `audit/session.context_fact.json`: the action `session.context_fact {fact, at}`, `fact` one of
  `overflow` (the guest error above), `compaction_started` / `compaction_finished` (a `session.hook` record of
  `PreCompact` / `PostCompact`), `turn_failed` / `turn_finished` (a `session.state idle` with / without `stop_error`),
  `answered` (a `usage` with `context_answered`; fixture `fixtures/audit/session.context_fact/valid/answered`),
  `at` the time of the guest's record, by which the hub orders the facts.
  Never a message or content.
  An older hub rejects that one item (`outbox.rejected`); nothing else changes.
  Added 2027-01-02: `fact` `conversation_renewed` - a `session.state` record with `conversation_renewed`: a person began a new conversation in the terminal.
  It is reported whatever state the runner has committed for the session meanwhile.
  The record of a guest without the change `CONVERSATION-RENEWED` counts when it repeats the state of a session at work or at rest and names another conversation.
  The hub stores its time like the one of `compaction_finished`, so the former conversation's overflow ends nothing.
  An older hub rejects that one item and decides as before; an older runner never sends it.
  Added 2027-01-02: `fact` `renewal_watched` - sent with each `overflow` of a guest with the change `CONVERSATION-RENEWED` and with its `at`: the runner that carried this overflow reports `conversation_renewed` too.
  Added 2027-01-02: `fact` `suspension_read` - the runner has read the guest's own `session.state suspended` of the session, `at` its time.
  The journal and the outbox keep their order, so every fact the guest wrote before that suspension lies before this item; the `session_transition` to `suspended` alone does not say so, because the runner commits its own pause before it reads the journal.
  Neither of the two is sent for a record that is read while the session is `resuming`.
  The hub keeps both in their audit rows only.
  It ends a `suspended` session only when its newest overflow came with `renewal_watched`, no `resuming` followed that overflow and `suspension_read` came after the newest `suspended`; an `idle` one it ends as before.
  An older hub rejects these items as well, and a runner never sends them for an older guest nor an older runner at all, so the suspended session is then left alone, also once both are newer.
  So the runner version rises by the raise file `runner_raises/PR-5501.json` of both packages (kind `rule`); the minimum runner version stays.
  Fixtures:
  `fixtures/audit/session.context_fact/`, `fixtures/outbox/audit/{valid/context-fact,invalid/context-fact-message}`.

## Device API and reasons

Producer: the hub; consumer: the runner and the web.

- `common.json#/$defs/session_failure_reason`, `enums/session-failure-reasons.json`: `context_overflow` - the hub
  ended the session because its conversation stayed too long for the model (`agent_hub.sessions.overflow`).
- `api/device-state.response.json`, desired session `context_refused`: `reason` `context_overflow` - the checkpoint's
  own session failed so; the runner starts a new conversation at once (emergency path `context_overflow`).
  An older
  runner reads an unknown reason as a failed start (`restore_failed`).
- `api/device-state.response.json`, desired session: the new optional `overflowed_sessions` (main sessions only, UUIDs,
  1 to 100): the task's sessions that failed `context_overflow`, sent whatever the entry offers or refuses (also with
  neither `context` nor `context_refused`).
  The runner restores none of their checkpoints, cached ones included, waits
  for no final checkpoint of them, and starts a new conversation when nothing else is left.
  An older runner ignores the
  field.
  Fixtures: `fixtures/api/device-state.response/{valid/overflowed-sessions,invalid/overflowed-sessions-empty}`.
- `common.json#/$defs/context_fallback_reason` and `context_reason`: `context_overflow` (audit
  `session.context_fallback`, the session row's `context_reason`; hub migration
  `20261210234751_context_overflow_fallback`, which also adds the session row's fact columns).

The failure reason and the fallback reason are new values of existing fields, with their texts in `errors.*.json`
and `resume.*.json`.

## Session row (ADR-371 addendum of 2026-12-11)

Producer: the hub; consumer: the web.

- `api/objects.json` `session_row`: the new optional `recovery_not_before` (a time or null) - while the hub's
  automatic next attempt waits for its time unplaced, when it continues by itself; null once a device has it and for
  every other session.
  The web shows it in the attempt's note (`resume.recovered.at`).
  An older web ignores it.
