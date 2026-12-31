# ADR-4681: what a device proves about a session at rest

Pull request #4681, [ADR-4681](../../docs/platform/adr/4681-the-hub-closes-delivered-tasks.md) section 7.

## The end of a turn was checked

- `guest/journal/record.json`, `session.state`: the optional `early_stop_checked`, the version of the hub's early-stop rule the guest applied to the final text of that turn without a finding (guest change `REST-CHECKED`).
  A record names `early_stop` or `early_stop_checked`, never both, and neither when the rule was not applied.
- `audit/session.turn_checked.json` and the outbox: the runner carries it as `session.turn_checked {rule}` for the turn end of a main session.
  It enqueues the report right after the `idle` transition of that turn, so the hub binds it to the session's newest transition and stores nothing when that one is no `idle`.
- Hub migration `20261231150000_session_turn_checked`: `hub.session.checked_turn_seq`, the transition of the newest turn end that was checked.
- The attention reason `done/end_unchecked` now says that nobody checked this turn, whatever runner the device has.

## Old and new side by side

- An older guest or runner sends no report: its turns stay unchecked, and the hub closes no task on them.
- An older hub rejects the one unknown outbox item; the transition before it and every other item of the push are stored.
- The previous hub code reads and writes `hub.session` without the column.
