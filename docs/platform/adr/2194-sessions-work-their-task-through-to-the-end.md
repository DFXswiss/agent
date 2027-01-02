# ADR-2194: Sessions work their task through to the end

Status: Proposed (2026-12-23, the owner's order of the same day).
Amended on 2026-12-23 by pull request #2310 (the findings of Review 2 of #2194): section "Amendment of 2026-12-23 (#2310)".
Amended on 2026-12-23 by pull request #2335 (the findings of the first and the second review of #2310's merged head): section "Amendment of 2026-12-23 (#2335)".
Amended on 2026-12-24 by pull request #2454 (the owner's order of 2026-12-24 on German answer verbs in a request): section "Amendment of 2026-12-24 (#2454)".
Superseded in part by [ADR-2911](2911-sessions-ask-nothing-open-steps-for-a-person.md) (2026-12-26): decision 3 and the section "Question gate" - a session asks no question for any reason, and since 2026-12-27 (#3282) it hands nothing to a person either: `person.request` is refused like a question.
The early-stop rule (since version 5) takes no line `Open for a person: ...` out any more, and neither a question nor an open step is a legitimate wait.
The principle, the goals and the section "Early stop" stay, and so does the switch `work_through`.
It amends [ADR-076](076-situation-view-and-attention-categories.md) section 3 (a question of a session names one reason of a closed list where the switch `work_through` is on) and [ADR-098](098-working-modes.md) section 3 (the refusals `mode_not_instructed` and `mode_needs` no longer send the session to ask).
It extends the principle of [ADR-989](989-orchestrator-decides-obvious-choices-itself.md), which the hosted orchestrator follows since 2026-12-11, to every session.
It amends step 8 of the instruction "fix merge conflicts" of [ADR-1088](1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md) section 9 (its version stays 2) and the job texts of [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) that tell a session to ask.

- [KONZEPT](../KONZEPT.md): [E-98](../KONZEPT.md#e-98), [E-76](../KONZEPT.md#e-76), [E-72](../KONZEPT.md#e-72)
- Deviates from DESIGN.md: no
- Summary: A session that is unsure of the right method evaluates how the repository and the platform already solve it, decides by the principle "consistent with what exists, and professional", records the decision and goes on.
  It does everything its task asks that it can do, asks a person only for one of four reasons (`sign_in`, `missing_access`, `reserved_approval`, `order_conflict`), and comes to a standstill only when all of its own work is done, its last answer naming each remaining point in one exact line.
  The question gate and the continuation of an early stop sit behind the switch `work_through`.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner's order of 2026-12-23, in the owner's words:

> das harness soll so gebaut sein dass die agents ihren task durcharbeiten, wenn sie nicht sicher sind was die richtige methode ist dann sollen sie evaluieren wie die bestehenden Lösungen aussehen und sie sollen immer nach dem Grundsatz "Konsistent zum bestehenden und profesionell" entscheiden.
> Sessions sollen so alles vollständig abarbeiten was sie tun können und erst wenn alles erledigt ist was sie so erledigen konnten zum stillstand kommen.

- The production example: task #2560 stood idle from 2026-12-22 17:35 UTC on a design question about pull request #2029.
  The repository's own rule [E-76](../KONZEPT.md#e-76) (a device decides nothing) already answered that question, so the session could have decided it itself and gone on.
- Until now the harness rules (`images/harness/RULES.md`) told a session in about a dozen places to "ask with `human.question`" - for a captcha, but also for an unclear mode, a stack, a conflict resolution or a target base - and `human.question` took any question.
- The hosted orchestrator already decides obvious and professional choices itself and asks only for real business decisions ([ADR-989](989-orchestrator-decides-obvious-choices-itself.md)); the sessions that do the work had no such rule.
- A question ends the turn of a main session, and the task waits for a person (`needs_decision/question`, ADR-076).
  Work that did not depend on the answer waited with it.

## Decision

1. **The principle.**
   A session that is unsure of the right method evaluates how the existing solutions in the repository and on the platform look - the code, the rules, the ADRs and earlier pull requests that solved the same kind of thing - and decides by the principle "consistent with what exists, and professional".
   It records the decision and its reason in the pull request text, or in its answer when there is no pull request, and goes on.
   Such a decision is never a question to a person.
2. **The three goals.**
   1. A session does everything its task asks that it can do; a point only a person can settle does not stop the rest, which it finishes first.
      Other work worth doing that the task does not ask for it names and does not do, as the harness rules of #2029 say (section "Who instructs you"), each in a line `Other work worth doing: ...`.
   2. A session comes to a standstill only when everything its task asks that it could do is done; its last answer then names each remaining point in one exact line: what is open, why only a person can do it, and the link or command that does it.
   3. A subagent reports to its main agent and does not ask; the main agent decides by the same principle.
3. **The closed list of reasons.**
   A person is really needed only for:
   - `sign_in`: a login, a captcha or a second factor;
   - `missing_access`: a missing right, connection or secret;
   - `reserved_approval`: an approval the rules reserve for a person, such as a release to production;
   - `order_conflict`: a contradiction to an explicit order of the person, or a change of the core the person decided.

   Every other open point - a design question, a choice between methods, a name, an unclear review finding, the resolution of a conflict, a step a rule leaves open - the session settles itself by the principle.
   `person.request` follows the same list.
4. **The rule texts.**
   `images/harness/RULES.md` gets the section "Work your task through to the end" (the order verbatim, the principle, the goals, the list and the two switched mechanisms), placed before "When only a person can decide".
   Every other place of the file that told a session to ask was reviewed: a place where a person is really needed keeps its question and names its reason; every other place now tells the session to evaluate, decide, record and go on, or to name the point in its last answer.
   The same review covers the texts outside the file that tell a session to ask: the refusals of `task.mode`, the refusal `workspace_dirty` of `github.merge_base`, the instruction "fix merge conflicts", the job texts of the working mode `coordinator`, the description of `browser_navigate` and the harness line of a rights profile.
   The instruction "fix merge conflicts" changes in all four copies and keeps its version 2: only the meaning of step 8 narrows, and the protocol between hub, tool and web is unchanged.
   The texts that tell a session what a person must do at GitHub or on the platform (an approval at GitHub, a draft hold, a missing workflow or writer, the steps of the agent tool's person) stay, each under one of the four reasons.
   An approval that protects against an irreversible or destructive act stays with the person as `reserved_approval`, as merging into `main`, a forced push, a release to production and spending money do.
   So deleting uncommitted work with `discard: true` of `github.merge_base` needs the person's agreement first ([ADR-084](084-fix-conflicts-by-merge-commit.md), KOR-48), while choosing the resolution of a conflict stays the session's own decision (Review 2 at 60f3a92).
5. **One switch.**
   The question gate and the continuation of an early stop sit behind the feature switch `work_through`; its state per environment is set in `src/agent_hub/features.json` (as `CONTRIBUTING.md` asks, this document does not repeat it).
   Behind it are the device-state fields `question_rule` and `early_stop_rule_version`, the route `GET /v1/device/early-stop-rule`, the job `earlystop.decide` and the notice kind `early_stop`.
   Switching it on or off in an environment is a one-line pull request of its own (CONTRIBUTING.md).
   The rule texts hold in both states: they say "Where the platform checks this" as the file does for other switched rules, and asking only for the four reasons is the rule in both states.

## Question gate

The contract change is `contracts/changes/QUESTION-RULE.md`; the hub names the rule and the device applies it ([E-76](../KONZEPT.md#e-76), as for `test_rule` of ADR-1594).

1. **The rule.**
   While the switch is on, the device state names `question_rule` `{reasons}` with the four reasons of decision 3 (`agent_hub.sessions.question_rule`); off, it is null, and an older hub has no field.
   A constant of the configuration: no statement, no route, so ADR-1191 holds unchanged for the device state.
2. **The operations.**
   `human.question`, `human.approval` and `person.request` take the optional parameter `reason` (`ops/objects.json#/$defs/question_reason`); the same list holds for all three.
   The runner records in its own store what the newest start of each main session handed its guest - the reasons, or none (`runner.session_question_rule`, migration `20261223111312_session_question_rule`); the record survives a restart of the daemon.
   A start being prepared is kept as `pending` and becomes the record only once the guest accepted it (its `session.state sandbox_ready`, the runner's observer `rules.questions`), so a start the guest refused or never took never changes what the guest holds.
   Since #2310 a guest with the change `WORK-THROUGH-ACCEPTED` names the rule of the start it accepted in that record, and exactly that rule becomes the record, so a retried hand-over with another rule does not change it either; for an older guest a retry with another rule can (decision 6).
   Since #2335 every start is an attempt of the runner's own, stored with the rule it hands (`runner.session_question_attempt`).
   The guest only acknowledges which start it accepted, by the attempt (`WORK-THROUGH-HANDOVER`) or by a rule that an outstanding attempt handed exactly (`WORK-THROUGH-ACCEPTED`), and the record becomes the rule the runner stored; an acknowledgement no outstanding attempt matches changes nothing and is logged.
   The runner's pre-check of the rules area (`agent_runner.rules.questions`, registered in `rules/op_prechecks.py`) refuses such an operation of a main session whose start handed the rule and whose `reason` is none of the reasons that start carried - missing or outside the list - with the operation error code `question_needs_reason` and the sentence
   `agent_guest.questions.REFUSED`, which tells the session to evaluate, decide by the principle, record and go on.
   The refusal is registered `rejected` like every local refusal.
3. **`AskUserQuestion`.**
   The tool carries no reason.
   The runner hands the rule with the start of a main session to a guest of the change `WORK-THROUGH`, also when it resumes one; while the session's start held it, the guest's control process denies the tool by its rule 2 with the sentence `agent_guest.questions.ASK_REFUSED` (deny reason `question_needs_reason` of `mcp/hook-deny-reasons.json`) and requests no `human.question`: nobody is asked.
4. **Subagents.**
   They are not checked here: the hub's check H4 denies their `human.question`, `human.approval` and `person.request` with `rights_denied` whatever the switch, and that answer stays theirs.
5. **Counting.**
   Refused operations are counted by type, state and error code (`list_workgroup_operations` with `group_by` `type`) and audited `operation.rejected`; a denied `AskUserQuestion` is audited `hook.denied` and counted in the metric `agent_runner_session_hook_denies_total`.
6. **Honest limits.**
   - A session whose guest holds no rule is unchecked until its next start: one that started before the switch went on, on a runner before the record, or while the hub's rule was out of form.
     Its guest passes `AskUserQuestion` on as before, and the pre-check, which reads the same start from the record, never refuses that question, so no session believes it asked while nobody sees the question.
     The guest and the pre-check agree about a start whose guest acknowledges the start it accepted (`WORK-THROUGH-ACCEPTED`, #2310; `WORK-THROUGH-HANDOVER`, #2335), because the record is the rule the runner stored with that start.
     For a guest with `WORK-THROUGH` alone they can disagree after a start whose answer was lost and that the runner prepared again with another rule, which the guest refused `id_conflict`: the record then holds the second rule while the guest holds the first, until the next start (corrected by #2310, Review 2 of #2194).
     That holds in both directions: from on to off the session is unchecked, from off to on a question its guest passed on is refused (stated by #2335).
     The switch going off leaves a session checked by its start's reasons until its next start, as its guest keeps refusing `AskUserQuestion` until then.
   - A session of an older guest (without `WORK-THROUGH`) is never checked: it gets no rule, and its operations pass as before; such a guest reads a `question_needs_reason` of another session as `params_invalid` with the same message.
   - A rule the runner cannot read is no silent default: the start hands no rule, records none, and the runner logs it with the session (`runner.rules question_rule_unusable reason=form`, as for the early-stop rule's `early_stop_unusable`); that session is unchecked, not half-checked.
   - The check sees only the name of the reason, never whether it is true: a session can name `missing_access` for a design question.
     The person sees the reason with the question: the situation view shows the reason of a `human.question` and a `human.approval` under its text, as a translated label (`web/src/ui/screens/home/Actions.tsx`; a question of a session before this change names none and is shown as before).
     The task captured by a `person.request` ends its description with the reason (`agent_runner.operations.register.described`).
     The gate makes every question say why only a person can answer it; it does not prove it.

## Early stop

The contract change is `contracts/changes/EARLY-STOP.md`; the pattern is the moved-target check of ADR-1316 P9b, built from the start on the hub ([E-76](../KONZEPT.md#e-76), [E-88](../KONZEPT.md#e-88)): the hub writes a text rule, the guest applies it to the text the hub must not read and names only
the rule's version and the kind, the hub decides from its own state and continues the session through its notices.

1. **Detection (the guest, `agent_guest.early_stop`; the rule `agent_hub.earlystop.rule`, version 1, version 2 since #2310, version 3 since #2335, version 4 since #2454).**
   - When a prompt is accepted whose sender line is not the platform's (an instruction of a person, or text typed into the pane), the control process sets the session's scope: `only` when the instruction restricts the whole task to an answer, a plan or a stop (pattern `only`: it ends with a question mark, opens
     with a stop, also a polite one, asks to answer, explain, plan, review or read only, asks for a plan and nothing after it, or forbids all change or all work, also in German), else `work`; a restriction of a part ("do not change the public API") leaves it `work`.
     A prompt of the platform leaves the scope as it is.
   - Both ways a main session runs read the same: the first program's hooks and the piped programs' worker, which accepts its prompts and ends its turns itself (`agent_guest.turn_rules`; before Review 2 at 60f3a92 the second program reported no early stop and no moved target branch).
   - The piped programs' worker reads a final text only for a session whose start carried the early-stop rule, and then against both rules (`turn_rules.piped_turn_ended`): with the switch off, an older hub or an older runner it behaves exactly as before this change, also for the moved-target rule, which has no switch of its own.
     The first program's hooks keep their moved-target reading unchanged.
   - At the end of a turn of a main session (`Stop`, never `StopFailure`) whose scope is `work` and whose final text the moved-target rule did not match, the guest reads the last 32,768 characters of the final text, casefolded, without the lines `Open for a person: ...` (`HANDED_LINE`) and `Other work worth doing: <what>` (`OTHER_LINE`), split into sentences.
     Of the last `closing_sentences` (4) sentences, from the last backwards, with a negation bound to open work or a next step taken out ("nothing is open", "I will not"): a question to the reader (`question`, only in the last `question_sentences` (2): a question mark at the end, "shall I", "do you want", "please confirm", "soll ich"), a
     next step the session announces itself (`announced`: an action it says it will take, "I will implement the migration", "I'll continue", "next step:", "once the run ends, I will", "in the next turn", "als Nächstes"), or work named as still to do (`open`: "still open", "remaining steps", "not yet done", "TODO", "noch offen"; a state such as "the pull request is open" is none).
   - The `idle` record then names `early_stop {rule, cause}`, never the text; the runner carries it as the outbox audit `session.stopped_early {rule, cause, at}`, `at` the device time of that turn end's `idle` transition, and the hub stores the case in `hub.early_stop_event` (migration `20261223084500_early_stop_event`, append-only).
   - The hub binds the case to exactly that transition, among the session's newest 64 (`TURN_SCAN_LIMIT`), takes only a version of the rule it wrote (`rule.VERSIONS`) and stores one case per turn end (`early_stop_event_turn`), so a late, repeated or replayed report never attaches to a later turn.
     Since #2310 two `idle` transitions of the session with the same device time bind no case (fail closed), and the report names the runner's turn number (`turn`, `runner.session_turn`), which the hub stores with the case and lists with the notice (`contracts/changes/EARLY-STOP-TURN.md`).
     Since #2335 that check is exact: the hub reads at most two `idle` rows of that millisecond over all of the session's transitions (index `session_transition_idle`), so a second one beyond the newest 64 binds no case either.
2. **Decision (the hub, job `earlystop.decide` at the moved-target check's interval, `agent_hub.movedtarget.jobs.DECIDE_INTERVAL_SECONDS` (30 s), while the switch is on, `agent_hub.earlystop.store`).**
   Each case once, in one transaction under the session's lock (`SESSION_LOCK`: two decisions of one session's cases count its continuations one after the other; tried, never waited for, point 17), in this order, each a `final` with its reason:
   - the place: the task is open (`task_closed`), the session is its newest main session and still runs on the device that reported the case (`superseded`, also every subagent - the outbox refuses a subagent's report - and a session moved to another device), it rests at the reported turn end (`newer_turn`: a person's prompt or a wake came first);
   - the kinds of task that rest by their own rules: a hosted orchestrator (`orchestrator`), a process analysis (`analysis`), the mode `monitor` (`monitor`), a mode whose turn rule answers no turn end (`unanswered`: the coordinator mode while its machine drives an open pull request with a change for the task
     and handed the session a job after the reported turn ended, or no person ever instructed it, so that job continues the session; every other early stop of a task in that mode is decided like any other, ADR-1417 addendum "An early stop no job continues");
   - pauses and stops: a session that is `suspended`, held by urgency or whose turn ended with a reason - a credit, budget or quota pause, a cut of the device (`paused`); one a person stopped or whose turn a person interrupted (`stopped`);
   - every legitimate wait (`legitimate`): a `human.question`, `human.approval` or `person.request` of the session since the person's prompt; a `task.complete` or `review.verdict` of the task that succeeded since the turn began; a `test.run` of the task that has not ended; a subagent of the task at
     work; an operation of the session that has not ended (one that answered `pending` with a wake, checks waited for with `wait_seconds`); a task the task captured with `person.request` that is not closed, also one of an earlier instruction (the read `agent_hub.tasks.completion._asked` keeps the task open for);
   - the bound (below): `no_person`, `limit`, `no_progress`.
   Else `ordered`: the session's device gets the hint `notice_now` and lists the notice of the kind `early_stop` (`agent_hub.notices.early_stop`), only while it is the device that reported the case.
   That gate needs no runner version: only a runner that carries this change reports an early stop, so the reporting device knows the kind; a number for the raise file `ADR-2194.json` would move with every raise file develop merges first and never converge (Review 1 at 3ef9efb).
   It is listed within the moved-target window `agent_hub.notices.moved_target.LIST_WINDOW` (six hours), while the session is idle, the task's newest main session and began no turn since.
   The listing reads again what the decision read for `paused` and `stopped`: a session an urgency hold holds, a person stopped, or whose last turn a person interrupted since the decision is listed nothing.
   The device hands it only to a session that is `idle`, never resumed from `suspended` for it, and only while, under the session's delivery lock, the session is still idle at the same turn and no instruction of a person waits (`IDLE_ONLY`): a waiting instruction is not handed first and followed by it.
   Since #2310 "the same turn" is the turn number the notice names (`turn`): every prompt the guest accepted since, also text typed into the pane and a prompt of the platform, holds it, as does an instruction already handed to the guest and not yet accepted (queue states `registered` and `typed`); a notice without a turn number is held.
   Since #2335 a guest of `WORK-THROUGH-HANDOVER` gets that turn with the registration and accepts the continuation only while it is still its count of accepted prompts, else withdraws it, so a turn accepted after the device's last check does not let it run after that turn.
   The device reports the outcome of that acceptance; for an older guest the registration stays the outcome (the limit).
   It goes as an instruction of the platform (not a person) with the hub's sentence (`agent_hub.earlystop.texts`), and the device reports its delivery.
3. **The bound.**
   At most `MAX_CONTINUATIONS` = `agent_hub.supervision.rules.MAX_WAKES` (2) continuations per instruction of a person, counted from the session's last instruction of a person - a `working` transition without a reason (a delivered prompt) or with `typed_prompt` (text a person typed into the pane) - as the supervision wakes a task at most `MAX_WAKES` times under one input of a person.
   The same instruction bounds the legitimate waits; the queue's count of delivered prompts does not change for it.
   A session without such an instruction is never continued (`no_person`); at the bound the case is `final` `limit` with the count; after a continuation in which the session started no operation that was not refused, the next early stop is `final` `no_progress`.
   The session then stays idle and a person sees it; only a new instruction of a person starts the count anew.
   So one instruction of a person costs at most two extra turns, and a session that only talks costs at most one.
4. **Counting.**
   Every decision is audited `session.early_stop {case_id, step, reason, answers}` on the session with the hub as actor (`ordered` names the cause as its reason, `final` the reason above), the delivery with the device as actor; the guest's report is the audit `session.stopped_early`; the device's read of the rule `read.device.early_stop_rule`.
   Continued stops and reached bounds are counted from these rows per reason and from the job's log line `earlystop.decide ordered=… limit=… no_progress=…`; no new metric.
5. **The switch off.**
   The device state names no `early_stop_rule_version`, the route `GET /v1/device/early-stop-rule` does not exist, the job reads nothing and no continuation is listed: the behaviour before the change.
   A session that keeps the rule from a start while the switch was on still reports its early stops until its next start, and the hub stores such a case while the switch is off; the job decides it only within its two-hour window once the switch is on again (stated by #2335).
   An older runner under a new hub hands no rule, reports no case and is listed nothing; a new runner under an older hub finds no version and hands no rule; an older guest gets no rule.
6. **ADR-1191.**
   The job's reads of a session's operations ask for the newest match in the order of `operation_session` (`ORDER BY created_at DESC, id DESC LIMIT 1`), as migration `20261222232441_attention_inputs_open` taught: without it the planner scanned `hub.operation` for a session with a long history.
   The tests that would time the routes, the outbox write, the notice outcome and the decision are `tests/platform/hub/earlystop/test_earlystop_timing.py` and, in generic plans at a long-running volume, `test_earlystop_plan_timing.py`, both with the audit and the urgency holds at volume.
   The routes and statements are not measured at volume: both tests run only in the suite `platform-runner`, which by the owner's decision of 2026-12-23 is not started, also not for a timing measurement, so the measurement is not planned (hub-call inventory [F-PR2194](../hub-call-inventory/F-PR2194.md), [F-PR2310](../hub-call-inventory/F-PR2310.md)).
7. **Which way the recognition leans, and its honest limits.**
   The recognition reads phrases in English and German, not meaning, so it errs; the two errors are not equal, and the rule leans the cheaper way (`agent_hub.earlystop.rule`, module docstring).
   - The answer-only scope is strict: an instruction counts as answer-only only when it asks as a whole for an answer, a plan or a stop and no clause of it asks for work; when unsure, it is work.
     Reading a work instruction as answer-only would silently switch the check off for it, which is the standstill this decision removes; reading an answer-only instruction as work costs at most two audited continuations.
   - The three causes keep their precision and do not chase every phrasing: other wordings are no early stop, and the session then stays as before this decision.
   - Recognised and tested causes: a question to the reader (a closing question mark, "shall/should I", a request to decide, confirm or choose); an announced step of the session ("I will", "let me", "next", "once …, I will", "ich werde", "als Nächstes"); work named as still open ("still open", "remaining steps", "not yet done", "TODO", "noch offen").
   - Recognised and tested exceptions, taken out first: a negation of open work or of a step (also "ich werde nicht"), open work named as finished, a status line whose value is none, the known closing courtesies, and the two line forms for a person and for other work.
     A finished statement is taken out in the listed forms.
     A verb-first form is not taken out after a negation directly before its verb (not, n't, never, yet) or with but, except or besides between its verb and the open work.
     The negation guard (`_EN_NOT`) applies to every verb-first form, also to the verbs the rule held before #2310, so "I have not addressed the remaining points." and "I have not removed the TODO." are open work; before #2310 they were read as finished.
     A partial result worded otherwise (a quantifier such as some, most, only, not all; an exception after the open work; the German forms; the plural TODOs) is read as finished and the turn is not continued, as on develop.
     So "I have not finished the TODO", "we haven't implemented the TODO yet" and "finished everything but the TODO" stay open work, while "fixed most of the remaining items", "removed the TODO but kept the test", "ich habe alles ausser dem TODO entfernt" and "not all TODOs are done yet" are read as finished.
   - Recognised and tested answer-only classes: (1) a question sentence that is no request for work, (2) a request or an imperative whose verb asks for an answer, (3) a stop that ends its clause, (4) only/just with answer, explain, plan, review or read, (5) a plan request, also in a request form, (6) a ban of all change or work; everything else is work.
   - A question sentence counts as a request for work only in the listed request forms: "can/could/would/will you", "would you mind / do you mind / would you be able to", "kannst/könntest/würdest/magst du", a tag question after an imperative (tags: ok, okay, alright, please, bitte, ja), a work clause after "then/dann/danach/anschliessend", and a German verb in the second person with "du" or "ihr".
     That German verb counts only when it is no auxiliary, modal or verb of perception, opinion or need (`_DE_AUXILIARY`) and no verb that asks for an answer.
     A request form counts as work when any of its coordinated verbs asks for work.
     In German, where the verb comes last, a request with a verb that asks for an answer counts as work when "und", "sowie", "oder" or "aber" joins another part to it, before or after that verb, even when that part asks for an answer as well.
     A request form whose object is a plan ("can you make a plan?", "kannst du einen Plan machen?") asks for no work, also with an inflected verb ("would you mind making a plan?") and without a question mark ("kannst du einen Plan machen.").
     A plan request counts only where the plan ends after the word "plan" - a punctuation mark, the end, or a word such as "for", "to", "first", "zur" or "und" - so "plan" as the first part of a name of work ("create a plan validator") is work, and so is a plan request worded with another word after "plan".
     Outside a request form, a clause that opens with an imperative verb which is not in the narrow class (2) is work, unless only/just makes it class (4); so "describe", "show", "answer" and "clarify" open work there, also after a question ("why does the test fail? describe it.", answer-only before #2310), while inside a request form they still ask for none.
     Class (4) names exactly these verbs, "analyze" and "prüfen" counting as review: every other verb after only/just/nur ("just check the build", "nur auflisten") is work.
     Outside a request form, "or" and "oder" join a clause as "and" and "und" do ("explain the failure or fix it" is work), and an auxiliary ("do", "have", "hat") asks for no work only before a subject or a negation ("then do it" is work).
     A work clause that follows a condition without punctuation - "and if needed fix it", "If so merge it", "und falls nötig behebe ihn" - is not recognised; this leans to answer-only.
     A work clause that opens with a preposition or a time word - "and after that fix it", "and for now revert the commit", "und nach dem Merge behebe es" - is not recognised; this leans to answer-only, as before version 3.
     Inside a request form, a part joined with "and", "plus", "also", "or" or "but" counts as work unless it opens with a word that asks for none.
     So an answer request that joins two nouns, adjectives or verbs with one of the conjunctions (und, sowie, oder, aber; and, plus, also, or, but) is read as work - the cheap direction: "the difference between merge and rebase", "whether it fails or passes".
     A request for work worded as another kind of question (for example in the third person or the passive: "Is someone going to fix this?", "Wird das noch behoben?", "Should this be fixed?") is read as a question, so its turn is not continued.
     This is one of the places where the rule leans to answer-only, because every question would otherwise count as work; another is a work clause after a condition or a preposition or time word (above).
     The third is an imperative of class (2): only "explain", "erklär", "erkläre", "erklärt", "erklären" and "tell me/us" or "sag mir/uns" before a question word (why, which, what, how, whether, if; warum, weshalb, welche…, was, wie, ob) open one.
     A noun or adjective of these stems ("Erklärung", "erklärende Kommentare"), a compound ("Explain-Plan") and the database command "explain analyze" are work, as are "answer", "clarify" and "tell me when", while such an imperative that names a document to write ("explain the flag in the README") is still read as an answer.
     Inside a request form every German answer verb asks for an answer only in its verb forms, built like the imperatives of class (2) (`rule._de_verb`), so "Kannst du die Erklärung im README ergänzen?" and "Kannst du den Vorschlag umsetzen?" are work (amendment of #2335, point 19; amendment of #2454, point 1).
   - Outside a question, a clause asks for work unless its opening word is known to ask for none (a question word, an auxiliary, a pronoun, an article, a negation, an imperative of class (2) or (4), or a verb of review, plan or stop), and another sentence that asks for work makes the whole instruction one of work.
   - A wrong continuation of a finished turn costs at most two prompts per instruction of a person, one after a turn that did nothing, each telling the session to say so in one sentence and end its turn, and every case is audited.
   - The scope lasts over a restart of the guest's control process and a stop of the VM; after a restored checkpoint it is unknown until the next instruction of a person, and the turn is then read like one of work ([ADR-4681](4681-the-hub-closes-delivered-tasks.md) section 7).
   - A wait the hub does not see (a person asked in plain text outside the platform) can be continued.
   - Recognition by text patterns is incomplete in principle: every list of wordings leaves out others, so an unrecognised wording is decided by the direction its kind leans.
     An instruction leans to answer-only for these wordings: a work clause after a condition without punctuation, a work clause that opens with a preposition or a time word, and a request for work worded as another kind of question.
     It leans to answer-only as well for an imperative of class (2) that names a document to write.
     Inside a German request form ("kannst/könntest/würdest/magst du", "könnt ihr", a verb in the second person with "du" or "ihr") a German answer verb counts only in its verb forms (`rule._DE_ANSWER`, one construct `rule._de_verb` for every stem).
     The verb endings are none, "-e", "-st", "-t" and "-en" (`rule._DE_ENDINGS`).
     The verb forms are the stems erklär, beschreib, sag, zeig, nenn, empfehl, empfiehl, denk and bevorzug with a verb ending.
     Zusammenfassen and vorschlagen count with the particle before the verb only in the infinitive, "zusammenfassen" or "vorschlagen" (`rule._DE_JOINED`).
     Their other forms with the particle before the verb ("zusammenfasst", "vorschlagt", "vorschlägst", "vorschlägt") stand only at the end of a subordinate clause, so they are no answer verbs: "Kannst du umsetzen, was du vorschlägst?" is work.
     They count as well as "fass" or "schlag" with a verb ending, or "schlägst" or "schlägt", when within 40 characters of the same sentence the particle "zusammen" or "vor" follows directly before ".", ";", ":", "!", "?", "," or the end.
     Prüfen and schauen count as "prüf" or "schau" with a verb ending when a word that begins with "ob" follows within 40 characters of the same sentence.
     A verb form ends at a word boundary that no hyphen follows.
     It counts only while no "und", "sowie", "oder" or "aber" starts between the request words and the verb, inside those 40 characters, or within 200 characters after the verb form (after its particle or "ob") in its sentence.
     It leans to answer-only for a word that has the letters of such a verb form, which the casefolded text cannot tell apart: for example a nominalised infinitive ("das Sagen"), the noun "Sage" and the undeclined participles "bevorzugt" and "erklärt" are read as answer verbs.
     A verb form counts wherever it starts within 200 characters after the request words in their sentence: after "kannst/könntest/würdest/magst du" or "könnt ihr", or after the verb in the second person, which may be the answer verb itself ("Beschreibst du mir den Fehler?").
     So it leans to answer-only as well where such a verb form stands in a clause of its own: "Kannst du den Test so reparieren, wie ich es beschreibe?" is read as answer-only.
     The same holds for a finite form of a simple verb and for the plural "vorschlagen" or "zusammenfassen" at the end of a subordinate clause, which have the letters of a request's verb: "Kannst du umsetzen, was du beschreibst?" and "Kannst du den Fix so bauen, wie wir es vorschlagen?" are read as answer-only.
     A verb form before the request words does not count: "Wie ich es beschreibe, kannst du den Test reparieren?" is work.
     It leans to work for every other wording: a clause whose opening word is not known to ask for none, an answer request that joins two parts with a conjunction, a plan request worded with another word after "plan", and a noun, adjective, participle-adjective or compound that begins with a German answer verb stem, also inside a German request form.
     So "Kannst du den Vorschlag umsetzen?", "Kannst du den Denkfehler beheben?" and "Kannst du die bevorzugte Variante umsetzen?" are work.
     It leans to work as well for "fassen" without "zusammen" and "schlagen" without "vor", for a particle further away or not directly before one of those marks or the end, and for a zu-infinitive ("vorzuschlagen") or a verb with another prefix ("nachschauen").
     A compound in which a German answer verb stem is not first is work inside a request form as well: "Kannst du die Fehlerbeschreibung ergänzen?" and "Kannst du die Zusammenfassung im README aktualisieren?".
     In English the request form reads an answer verb only where the request or a part joined in it opens, after at most three words such as "please" or "just" (`rule._ANSWER`).
     There "explanation" and "description" do not match, while a word that begins with the stem of an answer verb ("suggestion", "proposal", "comparison") does.
     A final text leans to no early stop: a question, a step or open work worded otherwise than the three causes is no early stop, and a partial result worded otherwise than the listed forms is read as finished.
     An instruction read as answer-only, and a final text read as no early stop, leave the early stop of that turn uncontinued: the session stops, and a person has to continue it.
     An instruction read as work lets an answer that ended early get a continuation within the bound, at most `MAX_CONTINUATIONS` (2) per instruction of a person, each audited.
     Further single wordings are follow-up work, not defects of this change (the owner's decision of 2026-12-24).
     The patterns in `agent_hub.earlystop.rule` are what decides, and this paragraph describes them without replacing them.

## Amendment of 2026-12-23 (#2310)

Pull request #2310 fixes the findings of Review 2 of #2194 behind the same switch `work_through`; the contract change is `contracts/changes/EARLY-STOP-TURN.md`.

1. **The turn identity of a continuation.**
   The runner counts the prompts each main session's guest accepted (`runner.session_turn`, runner migration `20261223165530_session_turn`), typed text and prompts of the platform included.
   `session.stopped_early` names that number as `turn`, and the hub stores it with the case (`hub.early_stop_event.turn`, hub migration `20261223165531_early_stop_turn`) and lists it with the notice.
   The runner hands the continuation only while, under the session's delivery lock, the session is idle at exactly that turn and no instruction waits or was handed to the guest (`agent_runner.notices.delivery.at_turn`).
   A device time was no identity: the journal stamps a page of records within the same millisecond, and the outbox sequence is 0 for a deferred report.
2. **One case per turn end, fail closed.**
   A report whose device time matches two `idle` transitions of the session binds no case (`agent_hub.earlystop.store.record`), so it never attaches to the later one.
3. **The accepted question rule.**
   A guest with the change `WORK-THROUGH-ACCEPTED` names the rule of the start it accepted in its `session.state sandbox_ready`; the runner records exactly that rule (`agent_runner.rules.questions.observe`), so a lost answer, a changed rule, a conflicting retry and a late acceptance leave the record at what the guest holds.
4. **The rule, version 2.**
   German coordination before the answer verb, imperatives that ask for an answer, plan requests in a request form and open work named as finished in more word orders (decision 7 of "Early stop" and `agent_hub.earlystop.rule`); a released hub may have sent version 1, so the version rises and the hub keeps accepting version 1 (`rule.VERSIONS`).
5. **The texts for a refused right.**
   A subagent reports a refusal and the work it could complete to its main agent; a main session does its independent work first and then asks with `human.question` and the reason `missing_access` (`agent_runner.queries.rights`, `agent_runner.profiles`).
6. **Switch off.**
   Nothing of this is listed, decided or handed with the switch off, but a session that keeps the rule from an earlier start still reports, and the hub stores its case (corrected by #2335); an older runner ignores `turn`, an older hub refuses a report with it (`outbox.rejected`, the hub deploys first), and an older guest keeps the former promotion of `pending`.

## Amendment of 2026-12-23 (#2335)

Pull request #2335 fixes the findings of the first and the second review of #2310's merged head behind the same switch `work_through`; the contract changes are `contracts/changes/EARLY-STOP-RULE-3.md` and `contracts/changes/WORK-THROUGH-HANDOVER.md`.

1. **Only the imperative of "erklären".**
   An imperative of class (2) opens with "explain", "erklär", "erkläre", "erklärt", "erklären" or "tell me/us" / "sag mir/uns" before a question word, never as the first part of a compound or in "explain analyze" (`rule._ASK`).
   So "Bitte erklärende Kommentare im Parser ergänzen." and "Erklärung im README ergänzen." are work again, as before #2310.
2. **Every conjunction joins.**
   A German request whose parts "und", "sowie", "oder" or "aber" join (`rule._DE_JOIN`) and an English request whose parts "and", "plus", "also", "or" or "but" join count as work when any part asks for work, as decision 7 of "Early stop" says.
   So "Kannst du den Fehler beheben oder mir erklären, warum das nicht geht?" and "Can you explain why it fails or fix it?" are work.
3. **The negation guard, stated.**
   Decision 7 of "Early stop" names that `_EN_NOT` holds for every verb-first form, also for the verbs the rule held before #2310, which #2310 changed without saying so.
4. **The rule, version 3.**
   A hub built after #2310 may have sent version 2, and a runner fetches the rule only for a version it does not hold (`agent_runner.rules.early_stop.take`), so changed patterns under the number 2 would never reach it.
   The version rises to 3, and the hub keeps accepting versions 1 and 2 (`rule.VERSIONS`).
   The form of the rule is unchanged, so the rule needs no guest change and no raise file of its own.
   It also holds the fixes of points 7 and 8.
5. **The continuation is accepted only at its turn.**
   The runner's check under the delivery lock could pass and a newer turn be accepted before the registration reached the guest, so the continuation ran after that turn.
   A guest of the change `WORK-THROUGH-HANDOVER` counts the accepted prompts from the runner's count at the start (`accepted_turns`) and registers a continuation only while its count is the turn it answers (`turn`).
   The acceptance of every prompt withdraws, in its own transaction, each unused continuation whose turn is no longer the count, journaled `prompt_refused unregistered` with its own prompt ID; one whose count moved otherwise is withdrawn when it is submitted.
   The device reports `delivered` or `held` only from that acceptance (`agent_runner.notices.delivery.settled`), and keeps the notice bound to the continuation in its store until the hub took the outcome (point 13).
   A continuation the guest refused for any reason (`prompt_refused`: `delivery_failed`, or `unregistered` when it withdrew it) is settled `held` as well: the runner marks its platform prompt refused (`runner.platform_prompt.refused_at`, runner migration `20261223213040_platform_prompt_refused`, Review 1 of #2335 finding 4).
   A registration the guest of the session's current VM never confirmed is registered once more as at the hand-over (point 15), so it creates the continuation anew in two cases only, the first after a refusal at the same turn the runner has not read yet.
   The second is when it goes to the guest of another VM than the one whose guest took it, whether the runner stored that guest's answer or not.
   Each such registration carries a new identity of its attempt, and only a refusal that names the bound one settles the continuation `held`, so the refusal of an earlier registration never settles the one the guest created anew (point 16).
   After a lost VM, a continuation the old guest accepted but whose acceptance the runner had not read is created again on the new VM and can run a second time, as an instruction is handed again there.
   What that first run did outside the VM, for example a push, a comment or an operation, can then happen twice: this is no at-most-once guarantee.
   The owner accepted this limit for this change on 2026-12-24, and it is an open point of the activation #2198.
   An older guest keeps the behaviour of #2310: its registration is the outcome.
   A session an older runner started on a guest of the change holds no count, so the guest refuses every continuation with its turn (`state_conflict`) and the runner reports it `held` until the session's next start: never a wrong continuation, only a missed one (the limit of a session started before the runner's upgrade).
6. **The runner keeps the rule of each start.**
   A guest named the rule back and the runner took it, so a null or a list it never sent, or a repeated acknowledgement, could change the record.
   Every start is now an attempt of the runner's own with the rule it handed (`runner.session_question_attempt`, runner migration `20261223203015_session_question_attempt`); the guest acknowledges only which attempt it accepted, and an acknowledgement no outstanding attempt matches changes nothing and is logged (`runner.rules question_ack_unmatched`).
   Each attempt records the form of acknowledgement its guest gives (`ack_form`: `attempt`, `rule` or `none`, from the guest's changes), and an acknowledgement counts only for an attempt of its own form.
   The guest and the pre-check agree about every start the runner recorded an attempt for and the guest acknowledged in the form that attempt expects.
   An acknowledgement that matches no outstanding attempt in that form - also one that names neither field while no attempt of a guest that names neither is the newest outstanding one - changes nothing and is logged.
   The one remaining exception is a guest with `WORK-THROUGH` alone after a retried start that changed the rule, until the next start ("Question gate" decision 6).
   After an unmatched acknowledgement, for example for a start an older runner prepared, the previous record stays until the next start: with a rule it refuses every question the guest passes on, without one (or without a record) the session is unchecked until then.
   The runner keeps that record on purpose: an acknowledgement it cannot match never loosens or tightens the check.
7. **Plans and imperatives.**
   A plan request counts only where the plan ends after the word "plan", also with an inflected verb and without a question mark, and outside a request form an imperative that is not of class (2) or (4) opens work ("Early stop" decision 7, which states the limits in the same words as `agent_hub.earlystop.rule` and `contracts/changes/EARLY-STOP.md`).
   The differences from the rule before #2310 are named in `contracts/changes/EARLY-STOP-RULE-3.md`.
8. **The binding of a report is exact.**
   The transition carries no identity of the runner's report, so the hub keeps binding by the device time and reads at most two `idle` rows of that millisecond over all of the session's transitions (index `session_transition_idle`, hub migration `20261223213041_session_transition_idle`); a second one also beyond the newest 64 binds no case.
9. **A turn is absent or a number.**
   A notice whose `turn` is null, or which carries a `turn` on another kind than `early_stop`, is malformed (`agent_runner.notices.delivery._turn_valid`); the contract refuses null.
10. **What the switch off leaves.**
    A session that keeps the rule from an earlier start still reports, and the hub stores the case while the switch is off ("Early stop" decision 5).
    The runner version rises by the raise file `runner_raises/PR-2335.json` of both packages, kind `rule`.
11. **Review 1 of #2335.**
    "or" and "oder" join a clause as "and" and "und" do, an auxiliary asks for no work only before a subject or a negation, and class (4) names exactly its documented verbs ("Early stop" decision 7, which also states the limit of a work clause after a condition).
    A continuation the guest refused is settled `held`, and a session an older runner started has its continuations held until its next start (point 5).
12. **Review 1 of #2335 at 5706a02.**
    "only" opens a clause as "just" and "nur" do, so the verb after it decides, and a work clause that opens with a preposition or a time word is a stated limit ("Early stop" decision 7).
    The exception of the question guarantee after an acknowledgement that matches no outstanding attempt is stated (point 6).
13. **Review 2 of #2335.**
    The device reads the acceptance and the turn of a continuation in one statement, so no acceptance is read as a newer turn without it.
    The acceptance of a newer turn withdraws a superseded continuation at once, so a working session is never told of it as a waiting instruction (point 5).
    The device binds the notice to the continuation's platform prompt before the registration goes out (`runner.platform_prompt.notice_id`) and counts a lost answer of the guest as registered.
    It registers a listed continuation again while it is not settled and settles a bound continuation also after its own restart; the binding goes once the hub took the outcome (point 15).
    Each attempt records the form of acknowledgement it expects, so an acknowledgement that names less than its start expects changes nothing and is logged (point 6).
    Before "nur" class (4) reads a German verb only in its imperative forms and never as the first part of a compound, still as version 3, which no released hub has sent (`contracts/changes/EARLY-STOP-RULE-3.md`).
14. **Review 1 of #2335 at 69f0b7e.**
    The device reads the binding of every listed continuation by its platform prompt, so a listed one is never handed again whatever the number of bindings, and reads the others page by page from where the page before ended, so every binding is read again within one fetch more than there are full pages.
    A held turn whose row the delivery already refused or withdrew is dropped without a refusal, so no prompt is refused twice (point 5).
15. **Review 2 of #2335 at 80407f6.**
    A prompt the guest's own worker submits is taken only as exactly its unused registration, never as typed text, because a row a newer turn withdrew must not run as a turn of no platform prompt.
    Every withdrawal of the guest goes through one function, and a refusal is journaled only when it actually removed an unused row, because a refusal of a row that is gone would contradict the outcome journaled when it went.
    A start records one of three forms of acknowledgement from its guest's changes, and a record that names neither field acknowledges only a start of a guest that names neither, because a guest that must name its attempt or rule and does not has not acknowledged that start (point 6).
    Every definitive answer of the guest below `500` to a registration is a refusal, also `401`, because the client raises another class for it while the guest holds nothing in either case.
    A registration again of a bound continuation keeps its refusal and is sent only while the binding is undecided, because a refusal crossing that registration must not be erased.
    The registration again is marked `again`, and the guest takes it only while the unused row of exactly that prompt still holds its turn, creating nothing, because a continuation the guest refused, withdrew or accepted must never come back (Review 1 of #2335 at 820195a, finding 2).
    A registration without the mark is taken as before, because a new hand-over after the runner settled the continuation `held` must be taken again.
    No state of the refusal is kept on the guest, because a marker that outlives its row would refuse that new hand-over for good and turn a passing typing failure into a final one.
    A continuation the guest withdraws for a resume is refused like one it could not type, because the resume hands only instructions again, and its registration again would find no row.
    A registration again goes only to a guest of the change that carries the mark, and to any other guest nothing is sent, because without the guest's turn guard a refused continuation could run (Review 1 of #2335 at 820195a, finding 3).
    A registration again is marked only after the guest of the session's current VM confirmed the registration with `2xx` (`runner.platform_prompt.notice_registered_vm`, Review 2 of #2335 at 4872965, finding 2; Review 1 of #2335 at 50aa2f6, finding 1).
    Until then it goes as at the hand-over, with its turn and without the mark, because the guest cannot tell a registration it never had from one it refused, withdrew or accepted, and only the runner knows whether the guest ever took it.
    A confirmation counts only for the VM whose guest gave it, because a resume on another VM moves the session to a guest that counts its turn but holds no row of the continuation, and would refuse a marked registration for good.
    Such a registration creates the continuation anew in two cases only, the first after a refusal at the same turn the runner has not read yet, as a new hand-over after that refusal does.
    The second is when it goes to the guest of another VM than the one whose guest took it, whether the runner stored that guest's answer or not.
    On the VM whose guest counted an acceptance or a newer turn, the guest's turn guard refuses it.
    A refusal of the earlier registration that the runner reads only then names an earlier attempt and settles nothing (point 16).
    After a lost VM, a continuation the old guest accepted but whose acceptance the runner had not read is created again on the new VM and can run a second time, as an instruction is handed again there; its effects outside the VM can then happen twice, the limit point 5 names.
    A continuation whose acceptance on a lost VM the runner never read is registered on the new VM, because the restored conversation normally comes from a checkpoint taken before that acceptance, and holding it back would leave the early stop uncontinued on the mere possibility of an acceptance nobody can read any more.
    An instruction is handled the same way: after `SessionService.vm_lost` (`src/agent_runner/sessions/service.py`) suspended its session, `Deliverer._head` (`src/agent_runner/prompts/deliver.py`) sets its `typed` row back to `registered` and `Deliverer._resume_then_send` hands it again to the guest of the resumed VM.
    The hub's `Retry-After` of a refused report of a bound continuation is kept with the binding, because the daemon's memory is lost with a restart.
    A bound continuation is never given up by a count of the device: it stays until the hub took the outcome or answered `404`, the guest refused it, or the task's wipe, because the device decides nothing the hub has not decided (rule E-76).
    A notice bound to nothing keeps the in-memory give-up of develop after `UNREPORTED_TRIES` fetches, because the hub counts such an answer after its own hold.
16. **Review 2 of #2335 at 25f020d.**
    Every registration of a bound continuation carries the runner's identity of its attempt (`attempt`, `runner.platform_prompt.notice_attempt`).
    The hand-over and a registration once more without the mark send a new one, bound before the request goes out; a registration marked `again` sends the bound one, because it creates nothing.
    The guest keeps the identity of the newest registration a row took and names it in that row's `prompt_accepted` and `prompt_refused`.
    The runner lets a refusal mark the platform prompt only when it names the bound identity or none, because a refusal of an earlier registration read after the guest created the row anew would tell the hub `held` for a continuation that runs.
    An acceptance counts whatever attempt it names, because the guest accepts a row only at its turn.
    The limit after a lost VM stays as point 5 names it, with its consequence stated.
17. **The session's lock is tried, never waited for.**
    A decision took the session's lock with `pg_advisory_xact_lock`, so a second decision of a case of the same session waited for the first one's commit, a hub statement over 100 ms (501 ms in the test run at 1541775).
    Every hub statement stays within 100 ms (ADR-1191), so the decision now tries the lock (`pg_try_advisory_xact_lock`), as the wakes try the task's prompt lock (`agent_hub.autofix.wake`, `agent_hub.openpulls.store`).
    While another decision of the session holds it, the decision reads and writes nothing (`agent_hub.earlystop.store.Decided.locked`), and the job neither counts the case as decided nor as failed.
    The case stays `found`, the job notes it, and its next pass decides it first (point 18); the job keeps no count of tries that could give it up.
    Two decisions of one session still never count its continuations at the same time, because only the one that holds the lock reads and writes.
18. **A skipped case is decided first by the next pass (Review 2 of #2335 at 217e299, point 1).**
    The scan's cursor moves past every case it read, also one then skipped as locked, and the scan reads only the last two hours (`store.SCAN_WINDOW`).
    So a skipped case behind a full pass, or near the window's end, could leave the scan undecided, and a repeated report stores no new case.
    The job therefore notes each skipped case in its memory (`agent_hub.earlystop.jobs._noted`), at most `jobs.NOTED_MAX` (50, a quarter of a pass).
    Each pass first reads the noted cases that are still undecided by their primary key, whatever their age (`store.noted`, `store._NOTED`), then scans with the rest of its limit.
    A noted case the scan returns again is tried once in the pass; one decided meanwhile, or no longer stored, leaves the note; one skipped again stays noted.
    No schema changes, because the note is a position of the process like the cursor, and the hub already keeps the case itself.
    A limit: when the note is full, a further skipped case is not noted and is left to the scan inside its window, as before this point.
    A limit: a restart of the hub loses the note; such a case is then found again only by the scan, inside the window.
19. **Only the verb forms of "erklären" ask for an answer in a request form (Review 2 of #2335 at 217e299, point 3).**
    The request form read every word of the stem as an answer verb (`rule._DE_ANSWER`), so "Kannst du die Erklärung im README ergänzen?" was answer-only.
    It now reads only the forms of class (2) (`rule._ERKLAEREN`, the one list `rule._ASK` uses as well) and "erklärst", never a noun, an adjective or a compound of the stem.
    The English nouns and adjectives "explanation" and "explanatory" do not match "explain" and were work already.
    The rule stays version 3, because no released hub has sent it (point 4), and nothing pins a digest of its patterns.
    "Early stop" decision 7 now states that the recognition is incomplete in principle, which way each kind of unrecognised wording leans, and what each direction causes.
20. **An older attempt never creates the continuation (Review 2 of #2335 at 217e299, point 2).**
    A first registration whose answer was lost could reach the guest's registry only after the unmarked retry had registered, been refused at the same turn and been settled `held`; it then created the row anew, and an acceptance of it had no binding that reported it.
    The guest now keeps the newest attempt of each prompt after the row went, until the session is forgotten, and refuses a registration with an older one by one comparison: `409 state_conflict`, nothing created, nothing journaled (`agent_guest.prompts._older`).
    The order is the time that opens each UUIDv7, which the runner makes ascend: a new attempt is later than the bound one and than every one the daemon's process made (`agent_runner.notices.delivery._attempt`).
    A UUIDv7 alone is no such order, because random bits order two of one millisecond and the wall clock may go back, also across a restart; the bound attempt and the process carry the order, so no column is added.
    The same attempt (a registration marked `again`) and a newer one are taken, and a registration without an attempt as before.
    This is no state of a refusal as point 15 rules out, because a new hand-over carries a newer attempt and is taken.
    The runner never reads the late `409`: its registrations of one session go one after the other under the delivery lock, so the earlier call had already ended with the lost answer.
    A limit: a new hand-over after the binding went takes its order from the daemon's process only, so after a restart whose clock went back below an earlier attempt of the same prompt the guest refuses it, and the runner settles it `held`; that continuation is missed, never run without its outcome.

## Amendment of 2026-12-24 (#2454)

Pull request #2454 carries out the owner's order of 2026-12-24 behind the same switch `work_through`; the contract change is `contracts/changes/EARLY-STOP-RULE-4.md`.

1. **Every German answer verb counts only in its verb forms in a request form.**
   The request form read every word that begins with one of the stems beschreib, sag, zeig, nenn, fass, empfehl, empfiehl, vorschlag, denk and bevorzug as an answer verb (`rule._DE_ANSWER`), so "Kannst du den Vorschlag umsetzen?" was answer-only and its early stop was not continued.
   One construct now builds the verb forms of every stem (`rule._de_verb`): the stem, a verb ending and a word boundary that no hyphen follows, and for a separable verb or "ob" the word it needs later in the sentence.
   "erklären" is no special case any more: its forms in a request form are those of the other stems, and the imperatives of class (2) are built with the same construct (`rule._ERKLAEREN`).
   "fass" counts only with the particle "zusammen" and "vorschlag" only as a verb form, also split ("schlägst du mir eine Lösung vor?"); "zusammenfassen" counts as well.
   With the particle before the verb both count only in the infinitive (point 4).
   "Early stop" decision 7 states the forms, the limits and which way each leans.
2. **The rule, version 4.**
   #2335 is merged, so a hub built from it may have sent version 3, and a runner fetches the rule only for a version it does not hold (`agent_runner.rules.early_stop.take`).
   The version rises to 4, and the hub keeps accepting versions 1, 2 and 3 (`rule.VERSIONS`).
   The form of the rule is unchanged, so the rule needs no guest change and no raise file of its own.
3. **Review 1 of #2454 at 4d73237.**
   The 40 characters between a verb and its particle or "ob" (`rule._DE_GAP`) could hold "und", "sowie", "oder" or "aber", so "Fasst du die Datei an und führst beide zusammen?" was answer-only; the gap is now made of `rule._DE_UNJOINED`, and the request is work.
   This also closes the same gap of "prüf" and "schau" before "ob" that version 3 had (`contracts/changes/EARLY-STOP-RULE-4.md`).
   Decision 7 now says that a verb form counts within 200 characters after the request words, not anywhere in the sentence.
4. **Review 2 of #2454 at 614709c.**
   The joined forms "vorschlägst" and "vorschlägt" were answer verbs, though German uses them only at the end of a subordinate clause, so "Kannst du umsetzen, was du vorschlägst?" and "Kannst du den Fix so bauen, wie es der Reviewer vorschlägt?" were answer-only; they were work in version 3.
   The owner's order of 2026-12-24 removes that form and asks to close the same trap for the other stems where no new rule is needed.
   So a separable verb with its particle before it now counts only in the infinitive (`rule._DE_JOINED` is "-en"): "zusammenfasse", "zusammenfasst", "vorschlage" and "vorschlagt" are no answer verbs either, and such requests are work.
   "vorschlage" and "vorschlagt" were answer verbs in version 3, so "Setzt ihr um, was ihr vorschlagt?" is work now and was answer-only before.
   The split forms ("fasst du ... zusammen?", "schlägst du ... vor?") stand only in a main clause, and the infinitive is the verb of "Kannst du mir eine Lösung vorschlagen?", so both stay.
   A finite form of a simple verb (erklär, beschreib, sag, zeig, nenn, empfehl, empfiehl, denk, bevorzug, and prüf or schau before "ob") and the plural "vorschlagen" or "zusammenfassen" look the same in a main and in a subordinate clause; telling them apart needs a new rule, so they remain a limit that leans to answer-only (decision 7).

## Alternatives

- **Keep asking and only answer faster.**
  The stall of task #2560 came from a question whose answer the repository already held; a faster answer would still have stopped every other piece of the work.
- **An open list of reasons, judged by the model.**
  A closed list can be checked by the platform and named in every refusal; an open one would let every design question pass as a reason.
- **Forbid `human.question` altogether.**
  A login, a missing right, a reserved approval and a contradiction to the person's order need a person; without the operation the session would end its turn in plain text, which the situation view does not show as a decision.

## Consequences

- Sessions record more decisions in pull request texts and answers, and the reviews read them like every other part of the change.
- A question to a person always names why only a person can answer it; the person sees the reason with the question and the approval in the situation view, and with a `person.request` at the end of the captured task's description.
- The coordinator's own question (job `ask`) names the reason `order_conflict`: the working mode the person chose cannot finish the pull request, so going on differently changes the way of working the person decided.
- A retry of a red check that DFXswiss/agent leaves to a person is asked with the reason `reserved_approval`.
- The new rules reach a session with the guest that carries the new `RULES.md` (its `harness_version`, 05-runner.md section 8); the texts of the hub, the runner and the web reach it with their own release.
