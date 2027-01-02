# WORK-THROUGH-HANDOVER – the continuation of an early stop is accepted only at its turn, and the question rule is the one the runner stored with the acknowledged start

ADR-027 section 3.
Additive.
Pull request #2335, the follow-up to #2310 (the findings of Review 2 of #2310); decision: [ADR-2194](../../docs/platform/adr/2194-sessions-work-their-task-through-to-the-end.md), section "Amendment of 2026-12-23 (#2335)"; the switch `work_through` of `src/agent_hub/features.json`.
It extends `EARLY-STOP.md`, `EARLY-STOP-TURN.md`, `EARLY-STOP-RULE-3.md` and `QUESTION-RULE.md`; everything they say holds unless this record changes it.

## Guest: change `WORK-THROUGH-HANDOVER`
- `POST /v1/sessions` takes `accepted_turns` (optional, integer 0 to 2147483647, `guest/sessions-create.request.json`): the runner's count of the main session's accepted prompts at this start (`runner.session_turn`).
  The guest counts every acceptance on from it, or from its own count when that is larger (`agent_guest.prompts.started`, `guest_meta` key `turns:<session>`).
  Without the field the guest keeps the count an earlier start of the same session gave it, so a resumed session counts on; a session that never got one takes no registration with `turn`.
- `POST /v1/sessions/{id}/prompts` takes `turn` (optional, integer 1 to 2147483647, `guest/session-prompts.request.json`): the turn the hub's continuation answers.
  The guest registers the prompt only while its count is that turn, else `409 state_conflict`, and holds the turn with the row (`guest_meta` key `turn_hold:<session>:<prompt>`).
- `POST /v1/sessions/{id}/prompts` takes `again` (optional, boolean, only with `turn`, else `400 request_invalid`): the runner's registration again of a continuation it already handed.
  The guest creates nothing for it: it queues the delivery again only while the unused row of exactly that prompt still holds that turn at its count, else `409 state_conflict`, so a registration again that crossed a refusal, a withdrawal or the acceptance never brings the continuation back.
  A registration without `again` behaves as before, so a new hand-over of the same prompt after a refusal is registered anew; no turn and no refusal outlive the row (Review 1 of #2335 at 820195a, finding 2), only the newest attempt (below).
- `POST /v1/sessions/{id}/prompts` takes `attempt` (optional, a UUID, only with `turn`, else `400 request_invalid`): the runner's identity of this registration.
  Since the change `COORDINATOR-ATTEMPT` (`COORDINATOR-ATTEMPT.md`) the guest takes `attempt` without `turn` too; a guest without that change still answers `400 request_invalid`.
  The row keeps the one of the newest registration it took (`guest_meta` key `turn_attempt:<session>:<prompt>`), and the guest keeps it after the row went, until the session is forgotten.
  The runner's attempts of one prompt ascend in the time that opens their UUIDv7, and a registration whose attempt is older than the kept one is `409 state_conflict`, creates nothing and journals nothing (`agent_guest.prompts._older`, Review 2 of #2335 at 217e299, point 2).
  The same attempt and a newer one are taken as before, and a registration without an attempt as before this check.
  So a first registration that reaches the guest only after a newer attempt was registered, refused and settled cannot create the row anew without a binding that reports it.
  It is no state of a refusal: a new hand-over of the prompt carries a newer attempt and is taken.
  The guest names it as `attempt` in that row's `session.state prompt_accepted` and in every `prompt_refused` of it (`guest/journal/record.json`, Review 2 of #2335 at 25f020d, finding 3).
  A row registered without one names none.
- A continuation the delivery withdraws for a resume is refused `delivery_failed` like one it could not type, because a resume hands only instructions again (`agent_guest.delivery.Delivery._drop`).
- The acceptance of every prompt of the session withdraws, in its own transaction, each unused row whose held turn is no longer the count, and journals `session.state prompt_refused` with the reason `unregistered` and that row's own `prompt_id` (`agent_guest.prompts._superseded`, Review 2 of #2335 finding 2).
  A held turn whose row the delivery already refused (`delivery_failed`) or withdrew for a resume is dropped without a refusal, so no prompt is refused twice (Review 1 of #2335 at 69f0b7e, finding 2).
  So a superseded continuation never waits unused in the registry, and the working session's next tool answer names no waiting instruction for it (`agent_guest.waiting`).
- A row whose count moved otherwise (a later start raised it) is withdrawn the same way when it is submitted - the hook answers `block` (`agent_guest.prompts.PromptRegistry.decide`) - and the delivery withdraws it under the pane lock before it types it (`withdraw_stale`); a row already withdrawn is never typed.
  So a newer turn accepted between the registration and the acceptance - a person's prompt, typed text, a prompt of the platform - never lets the continuation run after it or wait behind it.
- `POST /v1/sessions` takes `question_attempt` (optional, a UUID): the runner's identity of this start; the guest names it again in the `session.state sandbox_ready` record of the start it accepted (`guest/journal/record.json`) and keeps nothing else of it.
- `src/agent_guest/contract_changes/WORK-THROUGH-HANDOVER.json` names the three parts; the runner's gates are `guest_features.CONTINUATION_TURN`, `CONTINUATION_AGAIN` and `QUESTION_ATTEMPT` (`HANDOVER`).

## Runner
- The runner sends `accepted_turns` with the early-stop rule to a guest of the change (`agent_runner.rules.early_stop.amend`), and `turn` with the registration of a continuation (`agent_runner.modes.drivers.deliver`).
- With such a guest the registration is no outcome: the notice is `registered` and reported only once settled - `delivered` when the guest accepted it (its platform prompt marked accepted), `held` when a newer turn began without it (`agent_runner.notices.delivery.settled`, one statement for the acceptance and the turn, Review 2 of #2335 finding 1).
  The notice is bound to the continuation's platform prompt before the registration is sent (`runner.platform_prompt.notice_id`, `notice_covers`, `notice_turn`, the same runner migration as `refused_at`), so a lost answer of the guest counts as registered, and the outcome reaches the hub also after a restart of the daemon (Review 2 of #2335 finding 4).
  Only a definitive answer of the guest below `500` removes the binding and is `held`, whatever class the runner's client raises for it - also `401` (Review 2 of #2335 at 80407f6, finding 5).
  While the hub lists a bound continuation that is not settled and its session is still idle at its turn, the runner registers it again with every fetch, which the guest takes as the same registration and queues again after a restart of its control process (Review 2 of #2335 finding 3).
  Such a registration again is no new hand-over: it keeps a refusal of the platform prompt, and it is sent only while, in the transaction that checked the guest, the binding is still undecided (Review 2 of #2335 at 80407f6, finding 6).
  It is marked `again` and goes only to a guest of this change (`guest_features.CONTINUATION_AGAIN`); to any other guest nothing is sent, and the binding is left for the acceptance or a newer turn (Review 1 of #2335 at 820195a, finding 3).
  It is marked only once the guest of the session's current VM confirmed the registration with `2xx` (`runner.platform_prompt.notice_registered_vm`, the ID of that VM, Review 2 of #2335 at 4872965, finding 2; Review 1 of #2335 at 50aa2f6, finding 1).
  Until then - the daemon stopped after storing the binding, the guest was not reached, or its answer was lost - it is registered once more as at the hand-over, with its turn and without the mark, so a guest that never had it creates it at its turn.
  A confirmation counts only for the VM whose guest gave it: after a resume on another VM (`agent_runner.prompts.resume`), whose guest holds no row of the continuation, it is registered once more the same way, and the new guest's answer confirms it for that VM.
  A guest that took it and still holds its unused row creates nothing for it; one that accepted it, or withdrew it because a newer turn was accepted, refuses it at its turn.
  Once the runner settled a refused continuation `held` and the hub took that, the binding is gone, and the hub's next listing of the same prompt is a new hand-over that clears the refusal and is registered without `again`.
  The binding goes once the hub took the outcome or answered `404`, or the guest refused the registration; no count of the device gives it up, and the hub's `Retry-After` of a refused report is kept with it (`notice_not_before`), so a restart of the daemon keeps that time as well (Review 2 of #2335 at 80407f6, findings 7 and 8).
  A bound continuation that never settles - the guest neither accepts nor refuses it and the session begins no newer turn - stays bound until the task's wipe removes its row, read once per cycle of `BOUND_LIMIT`.
  A fetch reads the bindings of the listed notices by their platform prompts and the next page of the others after the page before, from the oldest again once a page is not full (`BOUND_LIMIT`, Review 1 of #2335 at 69f0b7e, finding 1).
  So a listed notice is never handed again, and every binding is read again within one fetch more than there are full pages.
  A continuation the guest refused for any reason (`prompt_refused`: `delivery_failed`, or `unregistered` when it withdrew it) is settled `held` as well: the runner marks its platform prompt refused (`runner.platform_prompt.refused_at`, runner migration `20261223213040_platform_prompt_refused`, Review 1 of #2335 finding 4).
  Every registration with `turn` carries `attempt`, bound before it is sent (`runner.platform_prompt.notice_attempt`, the same migration): a new one with the hand-over and with a registration once more without the mark, the bound one with a registration marked `again`.
  A new attempt is a UUIDv7 whose time is later than that of the bound attempt and of every attempt the daemon's process made before (`agent_runner.notices.delivery._attempt`), because random bits order two UUIDv7s of one millisecond and the wall clock may go back; no column is added for it.
  The daemon's registrations of one session go one after the other under its delivery lock, so a late `409` of an earlier registration never reaches the runner: that call already ended with the lost answer (`agent_runner.modes.drivers.deliver`).
  A refusal marks the platform prompt only when it names the bound attempt or none (`agent_runner.credentials.acting.prompt_refused`, Review 2 of #2335 at 25f020d, finding 3).
  So the refusal of an earlier registration that the runner reads after the guest created the row anew settles nothing; an acceptance counts whatever attempt it names.
- Every start of a main session is an attempt of its own (`runner.session_question_attempt`, runner migration `20261223203015_session_question_attempt`): a new UUID stored with the reasons that start hands, null for none, and the form of acknowledgement its guest gives (`ack_form`).
  The form is `attempt` for a guest of this change, `rule` for a guest of `WORK-THROUGH-ACCEPTED` without it, and `none` for an older guest.
  The record of what the guest holds (`runner.session_question_rule.reasons`) becomes the reasons the runner stored with the attempt the guest acknowledged, only for an attempt of the form the acknowledgement has.
  A guest of this change that received `question_attempt` names it together with `question_rule`, and the runner takes the stored rule of exactly that attempt, only for an attempt of the form `attempt`.
  A record that names `question_rule` alone counts only for the newest outstanding attempt of the form `rule` that handed exactly that rule.
  A record that names neither field counts only while the newest outstanding attempt is of the form `none` (Review 2 of #2335 at 80407f6, findings 3 and 4).
  That attempt and every older one go; `pending` stays only while a start prepared later is outstanding, and is never promoted by itself.
- An acknowledgement no outstanding attempt matches in its form changes nothing and is logged (`runner.rules question_ack_unmatched session=<id> attempt=<id or empty>`).
  Such are an attempt never issued or already acknowledged, a null or a list no outstanding attempt handed, a value out of form, a record that names less than its guest's form, and a record that names neither after a start an older runner prepared.
- One raise file, `runner_raises/PR-2335.json` in `agent_runner` and the same bytes in `agent_hub`, kind `rule` (ADR-1299, amendment of 2026-12-22); `MINIMUM` stays as it is (ADR-1932).

## Guarantees and their limits
- With a guest of this change a continuation of an early stop runs only at the turn it answers.
- A registration once more without the mark creates the continuation anew in two cases only, the first when the guest refused it at the same turn (`delivery_failed`) and the runner has not read that refusal yet, as a new hand-over after that refusal does.
  The second is when it goes to the guest of another VM than the one whose guest took it, whether the runner stored that guest's answer or not.
  That refusal names an earlier attempt than the one bound, so it settles nothing, and the outcome is the acceptance, the refusal or the newer turn of the row created anew.
  After a lost VM, a continuation the old guest accepted but whose acceptance the runner had not read is created again on the new VM and can run a second time, as an instruction is handed again there.
  What that first run did outside the VM, for example a push, a comment or an operation, can then happen twice: this is no at-most-once guarantee, a limit the owner accepted for this change on 2026-12-24 and an open point of the activation #2198.
- A limit of the attempt order: a new hand-over after the binding went takes its order from the daemon's own process only, so after a restart of the daemon whose clock went back below an earlier attempt of the same prompt, the guest refuses it `409` and the runner settles it `held`.
  That continuation is missed, never run twice or without its outcome.
- The guest and the pre-check agree about every start the runner recorded an attempt for and the guest acknowledged in the form that attempt expects.
  An acknowledgement that matches no outstanding attempt in that form - also one that names neither field while no attempt of a guest that names neither is the newest outstanding one - changes nothing and is logged.
  The one remaining exception is a guest with `WORK-THROUGH` alone after a retried start that changed the rule, until the next start.
  After an unmatched acknowledgement, for example for a start an older runner prepared, the previous record stays until the next start: with a rule it refuses every question the guest passes on, without one (or without a record) the session is unchecked until then.
  The runner keeps that record on purpose: an acknowledgement it cannot match never loosens or tightens the check (Review 1 of #2335 at 5706a02, finding 4; Review 2 of #2335 at 80407f6, finding 3).
- A guest of `WORK-THROUGH-ACCEPTED` without this change: the question record is exact as well, because its named rule counts only against an outstanding attempt of its form.
  Its continuations are handed as by #2310, so a turn it accepts after the runner's last check under the delivery lock and before the registration lets the continuation run after that turn.
- A guest of `WORK-THROUGH` alone names neither attempt nor rule: the start prepared last becomes the record, so after a lost answer and a retry with another rule the record can differ from what the guest holds until its next start, in both directions - from on to off the session is left unchecked, from off to on a question it passes on is refused.

## Compatibility
- Old runner, new guest: it sends neither field; the guest takes no registration with `turn`, has no count and names no attempt, so it behaves as before.
- New runner, old guest: the runner sends the fields only to a guest of the change (above).
- A session an older runner started on a guest of the change holds no count, so the guest refuses every continuation with its turn (`state_conflict`) and the runner reports it `held` until the session's next start: never a wrong continuation, only a missed one (the limit of a session started before the runner's upgrade).
- Hub: unchanged by this record; the runner's journal reports `prompt_refused unregistered` as before, and the hub audits it as `session.prompt_refused` without the attempt.
- Switch off: no rule is handed to a session started from then on, so no `accepted_turns` either; the attempts are written for every start of a main session, hold no content and are wiped with the task.
