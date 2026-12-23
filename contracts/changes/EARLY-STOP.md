# EARLY-STOP – the hub continues an early stop of a main session, bounded

Pull request #2194, part C (the owner's order of 2026-12-23: sessions work their task through and come to a standstill only when everything they can do is done).
A main session that ends its turn with a question in plain text, an announced next step or open work it can do itself is continued by the platform, within a bound, while the switch `work_through` is on.
The pattern is the moved-target check of ADR-1316 P9b (`contracts/changes/ADR-1316-P9b.md`): the hub writes the text rule, the guest applies it to the text (which the hub must not read) and names only the rule's version and the kind, and the hub decides from its own state and answers through its notices (E-76, E-88: a device decides nothing).

## Device: `GET /v1/device/early-stop-rule`
- `device`; answers the rule `{version, closing_sentences, question_sentences, patterns}` (`device-early-stop-rule.response.json`, `guest/objects.json#/$defs/early_stop_rule`), a constant of the release.
- Exists only while the switch `work_through` is on; read-logged `read.device.early_stop_rule`.

## Device state
- `early_stop_rule_version`: the version of the hub's rule, only while the switch is on; a runner that holds another version fetches the rule once and hands it to the main sessions it starts from then on.
- Absent from an older hub and while the switch is off: the runner then holds and hands no rule, and no case is reported.

## Guest (change `WORK-THROUGH`)
- The one guest change of #2194, shared with `QUESTION-RULE.md` (`src/agent_guest/contract_changes/WORK-THROUGH.json`): one guest version step.
- `POST /v1/sessions` takes `early_stop_rule`; the runner sends it only to a guest with the change, for a main session, also when it resumes one.
- When a prompt is accepted, a prompt whose sender line is not the platform's (an instruction of a person, or text typed into the pane) sets the session's scope in the control process: `only` when it asks only for an answer, a plan or a stop (the rule's pattern `only`), else `work`.
  A prompt of the platform (a continuation, a wake, a notice) leaves the scope as it is; after a restart of the control process a session has no scope until the next instruction of a person.
- At the end of a turn of a main session (`Stop`, never `StopFailure`) whose scope is `work` and whose final text the moved-target rule did not match, the guest reads the closing sentences of the final text (as many as the rule's `closing_sentences`, a question only in its `question_sentences`; the guest holds only physical bounds), without the lines that hand a point to a person
  (`Open for a person: <what> | <why only a person can do it> | <link or command>`) or name other work worth doing that the task does not ask for (`Other work worth doing: <what>`), and journals `session.state idle` with `early_stop {rule, cause}` (`question`, `announced`, `open`); never the text.

## Outbox: audit `session.stopped_early`
- `{rule, cause, at}`: the rule's version and kind the guest named and the time of its idle record, for a main session's normal turn end; the runner only carries it.
- The hub stores the case in `hub.early_stop_event` (append-only); an older hub refuses the item (`outbox.rejected`), and nothing else changes.

## Hub decision: job `earlystop.decide` (only while the switch is on)
- From the hub's own state only, in this order, each a `final` with its reason:
  the session is its open task's newest main session (`task_closed`, `superseded` - also every subagent), rests at the reported turn end (`newer_turn`);
  no hosted orchestrator (`orchestrator`), no process analysis (`analysis`), no monitor (`monitor`), no mode whose turn rule `answer_turn_end` is false (`unanswered`: the coordinator mode while its machine drives an open pull request of the task, whose next job continues the session; after a
  hand-back with no open pull request driven, `agent_hub.coordinator.store.normal_turns`, the task gets the turn rules of a task without the mode and its early stops are decided like any other);
  not suspended, held by urgency or ended with a reason (`paused`), not stopped or interrupted by a person (`stopped`);
  no legitimate reason (`legitimate`: the moved-target check's - a question, approval or person request since the person's prompt, a booked completion or verdict since the turn began, a running test, a subagent at work - an operation of the session that has not ended, and a task the task captured with `person.request` that is not closed, also one of an earlier instruction);
  a prompt of a person to count from (`no_person`); fewer than two continuations since that prompt (`limit`, with the count); after a continuation, an operation the session started since (`no_progress`, with the count).
- Else `ordered` with the count; the device gets the hint `notice_now`.
- Audit `session.early_stop {case_id, step, reason, answers}` for every decision (`ordered` names the cause as its reason) and for the delivery.

## Notices: kind `early_stop`
- `GET /v1/device/notices` lists the hub's continuation for the session's device only while the switch is on and only to a runner of the version the raise file `ADR-2194.json` gives (`agent_hub.notices.early_stop.EARLY_STOP_RUNNER`) or later; `POST /v1/device/notices/{id}` with `kind` `early_stop` records its delivery once.
- `line` is the hub's own sentence after the platform's prefix (`agent_hub.earlystop.texts.LINE`): an instruction of the platform, not of a person.
- The device hands it only while the session rests at its turn end and no instruction of a person waits (`TURN_BOUND`), and reports a lost delivery again (`REPORT_UNLISTED`), as for the kind `moved_target`.

## Runner version
- One raise file, `runner_raises/ADR-2194.json` in `agent_runner` and the same bytes in `agent_hub`, kind `rule` (ADR-1299, amendment of 2026-12-22); `MINIMUM` stays as it is (ADR-1932).
- The runner version is the frozen 11 plus the count of raise files, so this file gives the version of its position in develop's merge order, and `EARLY_STOP_RUNNER` is that version.
- Only `EARLY_STOP_RUNNER` names the number, because the position moves while another raise file merges first: `tests/platform/test_runner_raises_guard.py` (`GATES`, the guard's own merge order) then fails until the constant follows, and no other text goes stale.
- An older runner under the new hub hands no rule and is listed no continuation, so it behaves as before; a runner of this raise under an older hub finds no `early_stop_rule_version`, hands no rule and is listed nothing.

## Compatibility
- Old runner, new hub: no rule reaches its guests, no case is reported, no continuation is listed to it.
- New runner, old hub: no `early_stop_rule_version`, so no rule and no case; an old hub would refuse `session.stopped_early`, which is never sent.
- Old guest, new runner: the runner sends the rule only to a guest with `WORK-THROUGH`.
- Switch off: no field in the device state, no route, the job reads nothing and no continuation is listed - the behaviour before the change.
  A runner drops its rule with the next device state; a session it started with the rule before keeps it until its next start, and a case such a session still reports is stored and never decided while the switch is off (the job reads only the last two hours when it is on again).
