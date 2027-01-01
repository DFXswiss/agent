# ADR-4681: what settles an early stop

[ADR-4681](../../docs/platform/adr/4681-the-hub-closes-delivered-tasks.md) section 7; it extends [ADR-4681-session-rest.md](ADR-4681-session-rest.md).

- `guest/journal/record.json`, `session.state`: the optional `early_stop_scope` beside `early_stop_checked`: `work` when the last instruction of a person asked for work, `only` when it asked only for an answer, a plan or a stop (guest change `EARLY-STOP-SCOPE`).
- `audit/session.turn_checked.json` and the outbox: the optional `scope` with the same two words, carried by the runner.
- Hub migration `20261231235000_session_turn_worked`: `hub.session.worked_turn_seq`, the transition of the newest turn end that was checked with the scope `work`.
- No new reason of an attention record: `blocked/ended_early` now also stands for an early stop of an earlier turn that nothing settled since.

## Old and new side by side

- An older guest or runner names no scope: its turns count as checked, but settle no earlier early stop, so a task with one stays open and names its reason until a turn on the updated device.
- A runner that sends the scope to a hub from before this change has that one report rejected, so the turn stays unchecked and its task open; the hub is updated first.
- An older runner ignores the field of a newer guest.
- The previous hub code reads and writes `hub.session` without the column.
