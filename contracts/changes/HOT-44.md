# HOT-44 – contract changes

ADR-027 section 3 (additive; the hub of this change accepts every item an older runner sends).

- `enums/session-states.json` `transitions`: the one table of hub (`agent_hub.sessions.derive.TRANSITIONS`) and
  runner (`agent_runner.sessions.records.allowed`).
  Before, the hub allowed only `working` → `idle`,
  `idle` → `working`/`suspended`, `suspended` → `resuming` and `resuming` → `working`/`suspended` among the live
  states, while the runner reports every live state from every state that is neither final nor `stopping`; the table
  of this file was a third variant that no code read.
  Now: the start chain only forward (steps may be skipped); every
  state that is not final and not `stopping` may move to `working`, `idle`, `suspended`, `resuming`, `stopping`,
  `stopped`, `failed`; `stopping` only to `stopped`, `failed`; `stopped` and `failed` final.
  `tests/platform/contracts/test_session_transitions.py` compares the three for every pair of states.
- `outbox/objects.json` `body_session_transition` (both branches): optional `resync: true` - the runner's full
  current state of the session after the hub refused one of its transitions.
  The hub takes it from every state that
  has not begun to end (`stopping`, `stopped`, `failed` keep their rules).
  An older hub refuses such an item as
  `request_invalid` (unknown field); nothing else changes for it.
- `api/device-outbox.response.json`: a `rejected` result may name `state`, the hub's state of the session of a
  `session_transition` the state machine refused.
  An older runner ignores the field.
- Fixtures: `outbox/session_transition/valid/resync.json`, `outbox/session_transition/invalid/resync-false.json`,
  `api/device-outbox.response/valid/rejected-transition-state.json`,
  `api/device-outbox.response/invalid/ok-with-state.json`.
