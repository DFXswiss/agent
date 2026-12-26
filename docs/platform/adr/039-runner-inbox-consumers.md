# ADR-039: Runner inbox consumers

Status: Accepted (2026-11-21)
Amended 2026-12-26: the pull asks only for the kinds with a consumer, and a named fetch hands an event over ahead of
the cursor; the section "Amendment of 2026-12-26" replaces what the text below says about every event, the order per
scope and a repeated event ID.

- [KONZEPT](../KONZEPT.md): §6
- Deviates from DESIGN.md: no
- Summary: Runner inbox consumers (verified events to other areas)

## Context
05-runner.md §2.3/§2.4 make the inbox (RUN-03) pull every event of the device's scopes and verify it before anything
acts on it; the events are then needed by other areas: prompts (RUN-05), workgroup settings (operations), profiles
(harness context, `get_task_messages`) and others later.
ADR-027 §4 and ADR-028 list no extension point for this, a
package must not edit another package's module, and the consumers must never see an event that failed verification
or receive one out of order.

## Decision
The inbox discovers consumers with `registry.discover` (areas in sorted order), implemented in
`agent_runner/inbox/dispatch.py`:

- Module and attribute: `<area>/consumers.py:CONSUMERS`
  - Value: sequence of `Consumer(name, kinds, handle)`; names unique (`[a-z][a-z0-9._-]{0,63}`), `kinds` a non-empty subset of the event kinds of `04-crypto.md` §4.3.
    `handle(context, conn, event)` receives a `VerifiedEvent` (org, scope, `scope_seq`, `received_at`, checked header, decrypted body, the sealed event).

- Only events that passed E1–E5 (author right at `lh`, decertified platform devices excluded), L10 and decryption
  with a held scope key reach a consumer.
  Refused events are audited (`runner.inbound_rejected`) and never handed on.
- `handle` runs in the transaction that advances the scope's cursor (at-least-once).
  A consumer that raises rolls the
  transaction back; the scope waits and is retried at the next pull, so the order per scope is kept.
- Kinds without a consumer are verified (refusals audited) but not decrypted; only the cursor moves.
- `scope_seq` is assigned by the hub outside the signed header, so a hostile hub can serve an old, validly signed event
  again under a new `scope_seq`.
  The signed `event_id` (unique by E9) is the identity of an event: the inbox refuses an
  ID it already handled in this daemon (`event_conflict`), and every consumer MUST key its effects on `event_id`
  (prompts: `prompt_delivery.event_id`; "latest wins" kinds such as `settings.workgroup` compare the signed header,
  never the arrival order), so a replay across restarts has no effect either.

## Amendment of 2026-12-26
A device stood 38,000 events behind its workgroup, and every prompt waited behind them.
Since then (05-runner.md §2.3, `agent_runner/inbox/pull.py`):

- The pull names the kinds that have a consumer.
  Events of other kinds are neither received nor verified by the runner; the cursor passes them in one step.
- What a session waits for (a routed prompt, a child's `operation.params`, an awaited `operation.result`) is fetched
  by its own key, also ahead of the cursor and while a pull runs.
  Its hand-over is a transaction of its own that leaves the cursor where it is.
- The order per scope therefore holds within the pull only.
  A consumer may get a later event before an earlier one, and MUST NOT take the last arrival for the latest event.
- An event ID handled at the same `scope_seq` is passed without a second hand-over; at another `scope_seq` it is
  refused (`event_conflict`) as before.
  A begin and a named fetch skip an ID handled before they checked it at any place, without an audit; ahead of the
  cursor the pull still refuses the one at another place when it gets there.
  A pull and a fetch may check one event side by side, so this is judged again right before the hand-over, one at a
  time per event ID.

## Consequences
- RUN-05 and later packages add `consumers.py` in their own area and never edit the inbox.
- A permanently failing consumer blocks its scope (visible in the log as `runner.inbox consumer_failed`); consumers
  must be idempotent and should not raise for content they decide to ignore.

## Alternatives considered
Hint handlers for a synthetic per-event hint (no ordering, no transaction with the cursor), every area pulling for
itself (several cursors per scope, repeated verification), a central dispatch table in the inbox (edited by every
later package).

## Deviation from DESIGN.md
None beyond ADR-001.
