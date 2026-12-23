# EARLY-STOP-TURN – the continuation of an early stop answers exactly its turn, and the question rule is the accepted one

ADR-027 section 3.
Additive.
Pull request #2310, the follow-up to #2194 (the findings of Review 2 of #2194); decision: [ADR-2194](../../docs/platform/adr/2194-sessions-work-their-task-through-to-the-end.md), section "Amendment of 2026-12-23 (#2310)"; the switch `work_through` of `src/agent_hub/features.json`.
It extends `EARLY-STOP.md` and `QUESTION-RULE.md`; everything they say holds unless this record changes it.

## Outbox: audit `session.stopped_early`
- `turn` (optional, integer 1 to 2147483647, `audit/session.stopped_early.json` and the inline copy in `outbox/objects.json`): the runner's number of the reported turn - how many prompts the main session's guest accepted, typed text and prompts of the platform included (`runner.session_turn`, runner migration `20261223165530_session_turn`).
- The runner counts a turn with every `prompt_accepted` of a main session (`agent_runner.sessions.records.turn_began`) and names the count with the report; a session without a counted turn reports nothing.
- The hub stores it with the `found` row (`hub.early_stop_event.turn`, hub migration `20261223165531_early_stop_turn`, NULL for every other event and for a report of an older runner).
- The hub binds a report only to exactly one `idle` transition of its device time: when two transitions of the session have that time (a page of journal records stamped within one millisecond), it stores no case (fail closed, `agent_hub.earlystop.store.record`).

## Notices: kind `early_stop`
- An item names `turn` (`api/device-notices.response.json`, optional, integer 1 to 2147483647) when its case named one.
- The runner hands the continuation only while, under the session's delivery lock, the session is idle at exactly that turn, no instruction waits in the queue and none was handed to the guest and not yet accepted (queue states `pending`, `registered`, `typed`; `agent_runner.notices.delivery.at_turn`, `agent_runner.prompts.wake.instruction_waits` with `handed`); any other state holds it.
- An item without `turn` is held: a new runner hands no continuation it cannot bind to a turn.
- A turn number in another form makes the notice malformed (`notice_of`, logged `notice_invalid`).

## Guest: change `WORK-THROUGH-ACCEPTED`
- `session.state sandbox_ready` of a main session names `question_rule` (`guest/journal/record.json`): the rule of the very start that record accepts, `{reasons}` or null when that start handed none (`src/agent_guest/contract_changes/WORK-THROUGH-ACCEPTED.json`).
- The runner records exactly that rule (`agent_runner.rules.questions.observe`) and clears `pending` only when it is the same rule: a lost answer, a retry with a changed rule that the guest refused `id_conflict`, and a late acceptance leave the record at what the guest holds.
- A record without the field (an older guest) promotes `pending` as before (`QUESTION-RULE.md`, the documented limit of ADR-2194).

## The rule, version 2
- `agent_hub.earlystop.rule.VERSION` is 2 and `VERSIONS` holds 1 and 2: a report of a guest that still holds version 1 is stored as before.
- The answer-only classes and the finished-work exceptions read more forms (ADR-2194, "Early stop" decision 7); the form of the rule (`device-early-stop-rule.response.json`) is unchanged.

## Runner version
- One raise file, `runner_raises/PR-2310.json` in `agent_runner` and the same bytes in `agent_hub`, kind `rule` (ADR-1299, amendment of 2026-12-22); `MINIMUM` stays as it is (ADR-1932).

## Compatibility
- Old runner, new hub: it reports no `turn`, so its cases store none and its notices list none; it ignores the field and hands as on develop.
- New runner, old hub: an older hub refuses a report with `turn` (`outbox.rejected`, as for every new field); the hub is updated before the runners (`runbooks/hub-operation.md`).
- Old guest, new runner: its `sandbox_ready` names no rule and the former promotion applies; the turn is counted by the runner from the records every guest writes.
- Switch off: no rule is handed, no case is reported, decided or listed - the behaviour before the change; the turn count is kept, carries no content and is wiped with the task.
