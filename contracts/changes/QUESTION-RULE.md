# QUESTION-RULE – a question to a person names what only a person can do

ADR-027 section 3.
Additive.
Decision: [ADR-2194](../../docs/platform/adr/2194-sessions-work-their-task-through-to-the-end.md), the owner's order of 2026-12-23; the switch `work_through` of `src/agent_hub/features.json`.
Changed by `contracts/changes/OPEN-STEPS.md` (ADR-2911): a question is refused whatever its reason and whatever the switch, and the rule names the reasons of a `person.request` alone, with `security` added.
Changed again by `contracts/changes/NO-HANDOVER.md`: a `person.request` of a session is refused whatever its reason, so only an older runner still checks the reasons of the rule.
The hub names the rule and the device applies it ([KONZEPT E-76](../../docs/platform/KONZEPT.md#e-76), ADR-820), as for `test_rule` (ADR-1594).

## Hub: `GET /v1/device/state`
- `question_rule` (`api/device-state.response.json`, `guest/objects.json#/$defs/question_rule`): `{reasons}`, the closed list of what only a person can do - `sign_in`, `missing_access`, `reserved_approval`, `order_conflict` (`agent_hub.sessions.question_rule`); null while the switch is off.
- A constant of the configuration, sent to every device: no statement, no route (ADR-1191 holds unchanged for the device state).
- An older runner reads past the field and checks nothing.

## Operations
- `ops/objects.json`: `human.question`, `human.approval` and `person.request` take the optional `reason` (`#/$defs/question_reason`, a reason name `^[a-z][a-z_]{0,31}$`); which names count is the hub's rule, so a change of the list is no contract change.
- `enums/operation-error-codes.json` (and `common.json#/$defs/operation_error_code`): `question_needs_reason` - a `human.question`, `human.approval` or `person.request` of a main session whose `reason` the rule does not name (missing, or a name outside the list).
  The runner refuses it in the pre-check of the rules area (`agent_runner.rules.questions`) and registers it `rejected` with its code, so the hub counts the refusals per type, state and error code (`list_workgroup_operations` with `group_by` `type`, the audit `operation.rejected`).
  Its message tells the session to evaluate how the repository and the platform already solve it, decide by the principle "consistent with what exists, and professional", record the decision with its reason and go on (`agent_guest.questions.REFUSED`).
- The pre-check reads what the session's newest start handed its guest (`runner.session_question_rule`, the runner's own store, migration `20261223111312_session_question_rule`): it checks a session only when that start handed the rule, and against the reasons it carried, so it never refuses a question the guest passed on from `AskUserQuestion`; the record survives a restart of the daemon.
- The runner keeps a start's rule as `pending` while it prepares the start and makes it the record only when the guest accepted that start (its `session.state sandbox_ready`, the observer `rules.questions`): a start the guest refused or never took never changes what the pre-check reads.
- Since #2310 a guest with the change `WORK-THROUGH-ACCEPTED` names the rule of the start it accepted in that record (`question_rule`, null for none), and the runner records exactly that rule: a lost answer, a retry with a changed rule that the guest refused `id_conflict`, and an acceptance that arrives late leave the record at what the guest holds (`contracts/changes/EARLY-STOP-TURN.md`).
  For a guest with `WORK-THROUGH` alone the record names no rule and `pending` becomes the record as before: there a retry with another rule can leave the record at a rule the guest does not hold until the next start, in both directions (ADR-2194, question gate decision 6).
- Since #2335 the guest only acknowledges which start it accepted, and the runner promotes the rule it stored itself with that start's attempt (`runner.session_question_attempt`).
  Each attempt records the form of acknowledgement its guest gives (`ack_form`: `attempt`, `rule` or `none`, from the guest's changes), and an acknowledgement counts only for an attempt of its own form.
  A guest of `WORK-THROUGH-HANDOVER` that received the attempt names it together with the rule, and the runner takes the attempt's stored rule, only for an attempt of the form `attempt`.
  A rule named alone, by a guest of `WORK-THROUGH-ACCEPTED`, counts only for the newest outstanding attempt of the form `rule` that handed exactly that rule; a record that names neither, of a guest with `WORK-THROUGH` alone, counts only while the newest outstanding attempt is of the form `none` (`contracts/changes/WORK-THROUGH-HANDOVER.md`).
  The guest and the pre-check agree about every start the runner recorded an attempt for and the guest acknowledged in the form that attempt expects.
  An acknowledgement that matches no outstanding attempt in that form - also one that names neither field while no attempt of a guest that names neither is the newest outstanding one - changes nothing and is logged (`runner.rules question_ack_unmatched`).
  The one remaining exception is a guest with `WORK-THROUGH` alone after a retried start that changed the rule, until the next start.
  After an unmatched acknowledgement, for example for a start an older runner prepared, the previous record stays until the next start: with a rule it refuses every question the guest passes on, without one (or without a record) the session is unchecked until then.
- The person sees the reason with the question: the situation view shows it under a `human.question` and a `human.approval`, translated (an older question names none and is shown as before), and a `person.request` ends the captured task's description with it.
- A rule the runner cannot read hands no rule, records none and is logged with the session (`runner.rules question_rule_unusable reason=form`): that session is unchecked until its next start, never half-checked and never silent.
- A subagent is not checked: the hub denies its `human.question`, `human.approval` and `person.request` with `rights_denied` (check H4), whatever the switch.

## Guest: change `WORK-THROUGH`
- `POST /v1/sessions` takes `question_rule` (`guest/sessions-create.request.json`); the runner sends it only to a guest with the change, for a main session while the hub names a rule, also when it resumes one; the guest keeps the rule of the session's newest start.
- While the start held the rule, the guest denies `AskUserQuestion` of the main session by rule 2 with the sentence `question_needs_reason` of `mcp/hook-deny-reasons.json` (`mcp/objects.json#/$defs/deny_reason`) and requests no `human.question`: the tool carries no reason.
  The denial is audited as `hook.denied` and counted in `agent_runner_session_hook_denies_total`.
- Only the sessions of a guest with the change are checked by the runner: an older guest's session asks as before.
  A guest without the change reads `question_needs_reason` of another session (`get_operation`, `list_operations`, `list_workgroup_operations`) as `params_invalid` with the same message (`agent_runner.subagents.guest_features.QUESTION_CODES`).
- A session whose guest holds no rule - it started before the switch went on, on a runner before the record, or while the rule was out of form - is not checked until its next start: its guest passes `AskUserQuestion` on as before, and the question reaches the person as the guest told the session.

## Compatibility
- A new hub with an older runner or guest: the runner reads past `question_rule`, hands nothing and checks nothing; no refusal, no crash.
- A new runner or guest with an older hub: the device state has no `question_rule`, so nothing is handed or checked; a `reason` a session sends is not checked, travels with the operation's parameters as every parameter does, and an older hub, which knows no reason, does not show it.
- The switch off: nothing is handed or checked, as with an older hub, but a `reason` a session sends is still conveyed and displayed: the situation view shows it with a `human.question` or `human.approval`, and the task a `person.request` captures ends its description with it.
  "Not checked" never means "not displayed or conveyed".
- The hub is updated before the runners, as for every contract change (`runbooks/hub-operation.md`); the hub knows the new error code before any runner sends it.
- The change rides on the pull request's one raise file, `runner_raises/ADR-2194.json` (both copies, kind `rule`, ADR-1299 amendment of 2026-12-22): its reason names that a runner of the previous version ignores `question_rule`, so its sessions' questions are not checked; `MINIMUM` does not rise for it (ADR-1932: a business rule never raises it).
- The hub sends `question_rule` to every runner and withholds it from none: as with `moved_target_rule_version` and `default_models` (`PR-2029.json`), an older runner reads past the field, and its sessions are unchecked as before - the documented limit -, while withholding would change nothing.
- Only the notice kind `early_stop`, which an older runner would drop, is withheld: it goes only to the device that reported its case (`EARLY-STOP.md`).
