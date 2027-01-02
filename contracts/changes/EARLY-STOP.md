# EARLY-STOP – the hub continues an early stop of a main session, bounded

Pull request #2194, part C (the owner's order of 2026-12-23: sessions work their task through and come to a standstill only when everything they can do is done).
A main session that ends its turn with a question in plain text, an announced next step or open work it can do itself is continued by the platform, within a bound, while the switch `work_through` is on.
The pattern is the moved-target check of ADR-1316 P9b (`contracts/changes/ADR-1316-P9b.md`): the hub writes the text rule, the guest applies it to the text (which the hub must not read) and names only the rule's version and the kind, and the hub decides from its own state and answers through its notices (E-76, E-88: a device decides nothing).

## Device: `GET /v1/device/early-stop-rule`
- `device`; answers the rule `{version, closing_sentences, question_sentences, patterns}` (`device-early-stop-rule.response.json`, `guest/objects.json#/$defs/early_stop_rule`), a constant of the release.
- Exists only while the switch `work_through` is on; read-logged `read.device.early_stop_rule`.

## Device state
- `early_stop_rule_version`: the version of the hub's rule, only while the switch is on; a runner that holds another version fetches the rule once and hands it to the main sessions it starts from then on.
- Absent from an older hub and while the switch is off: the runner then holds and hands no rule to a session it starts from then on.
  A session it started with the rule before keeps it until its next start and still reports its early stops, and the hub still stores such a case while the switch is off; it only decides and lists nothing (section "Compatibility").

## Guest (change `WORK-THROUGH`)
- The one guest change of #2194, shared with `QUESTION-RULE.md` (`src/agent_guest/contract_changes/WORK-THROUGH.json`): one guest version step.
- `POST /v1/sessions` takes `early_stop_rule`; the runner sends it only to a guest with the change, for a main session, also when it resumes one.
- When a prompt is accepted, a prompt whose sender line is not the platform's (an instruction of a person, or text typed into the pane) sets the session's scope in the control process: `only` when it asks only for an answer, a plan or a stop (the rule's pattern `only`), else `work`.
  A prompt of the platform (a continuation, a wake, a notice) leaves the scope as it is.
  The guest keeps the scope over a restart of the control process, and reads a turn without a known scope like one of work (`EARLY-STOP-KEPT-SCOPE.md`; before that change such a turn was not checked).
- At the end of a turn of a main session (`Stop`, never `StopFailure`) whose scope is `work` and whose final text the moved-target rule did not match, the guest reads the closing sentences of the final text (as many as the rule's `closing_sentences`, a question only in its `question_sentences`; the guest holds only physical bounds), without the lines that hand a point to a person
  (until version 4: `Open for a person: <what> | <why only a person can do it> | <link or command>`) or name other work worth doing that the task does not ask for (`Other work worth doing: <what>`), and journals `session.state idle` with `early_stop {rule, cause}` (`question`, `announced`, `open`); never the text.
  Since version 5 (`contracts/changes/NO-HANDOVER.md`) no line that hands a point to a person is taken out.
  Since version 6 (#3561) a report of what is impossible for the session no longer excuses a review or an approval of the session's own work (tests, documentation, a design and the like) that it parks on a person in the same sentence; a further protection stays part of the report.
  Since version 7 the sentence "The branch now requires a person's approval" is finished work again, since it says what a protection of the branch does.
  The thing after a noun of the session's work decides as well ("the test deployment" is no test), and work named before the protection of the merge is found.
  Since version 8 (the follow-up of #3587) the sentence "The branch now awaits a person's decision" is open work again, since a wait or a decision is no protection of the branch.
  A review of a site, or of a deployment for something ("someone must review the docs site for typos"), is work a session does itself; an approval of the site or the deployment stays part of the report.
- The rule's pattern `negated` also takes out a negation of a step (also "ich werde nicht"), open work named as finished, a status line whose value is none and the closing courtesies it knows, so none of them is an early stop; a real question stays one.
  A finished statement is taken out in the listed forms.
  A verb-first form is not taken out after a negation directly before its verb (not, n't, never, yet) or with but, except or besides between its verb and the open work.
  The negation guard (`_EN_NOT`) applies to every verb-first form, also to the verbs the rule held before #2310, so "I have not addressed the remaining points." and "I have not removed the TODO." are open work; before #2310 they were read as finished.
  A partial result worded otherwise (a quantifier such as some, most, only, not all; an exception after the open work; the German forms; the plural TODOs) is read as finished and the turn is not continued, as on develop.
  So "I have not finished the TODO", "we haven't implemented the TODO yet" and "finished everything but the TODO" stay open work, while "fixed most of the remaining items", "removed the TODO but kept the test", "ich habe alles ausser dem TODO entfernt" and "not all TODOs are done yet" are read as finished.
- The answer-only scope is strict: the pattern `only` matches an instruction only when no clause of it asks for work; when unsure, the instruction is one of work.
  The recognised answer-only classes are (1) a question sentence that is no request for work, (2) a request or an imperative whose verb asks for an answer, (3) a stop that ends its clause, (4) only/just with answer, explain, plan, review or read, (5) a plan request, also in a request form, (6) a ban of all change or work; everything else is work.
  A question sentence counts as a request for work only in the listed request forms: "can/could/would/will you", "would you mind / do you mind / would you be able to", "kannst/könntest/würdest/magst du", a tag question after an imperative (tags: ok, okay, alright, please, bitte, ja), a work clause after "then/dann/danach/anschliessend", and a German verb in the second person with "du" or "ihr".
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
  Inside a request form every German answer verb asks for an answer only in its verb forms, never as a noun, an adjective, a participle-adjective or a compound that begins with its stem, so "Kannst du die Erklärung im README ergänzen?" and "Kannst du den Vorschlag umsetzen?" are work (#2335, `EARLY-STOP-RULE-3.md`; #2454, `EARLY-STOP-RULE-4.md`, which names the forms and the limits).
  Outside a question, a clause asks for work unless its opening word is known to ask for none.
  Reading work as answer-only would silently switch the check off for it, while the other error costs at most two audited continuations.
- The three causes keep their precision and do not chase every phrasing: the detection reads the phrase classes ADR-2194 decision 7 lists, in English and German, not meaning, and another wording is no early stop.
- The piped programs' worker sets the scope of each prompt it accepts and reads the final text of each successful turn the same way (`agent_guest.turn_rules`); an interrupted or failed turn is no such turn end.
- The piped programs' worker reads the final text only for a session whose start carried the early-stop rule (`turn_rules.piped_turn_ended`), and then against both rules; without it (the switch `work_through` off, an older hub or runner) its turn ends stay as before this change, also without the moved-target answer, which has no switch of its own.
- The first program's hooks read the moved-target rule as before, whatever the switch.

## Outbox: audit `session.stopped_early`
- `{rule, cause, at}`: the rule's version and kind the guest named, and the device time of the `idle` transition of that turn end, which the runner enqueues before the report in the same transaction; for a main session's normal turn end; the runner only carries it.
- The hub stores the case in `hub.early_stop_event` (append-only) with the pushing device (`device_id` of the `found` row), on which the session runs, bound to exactly the `idle` transition of that time among the session's newest `TURN_SCAN_LIMIT` (64) transitions; a report whose turn end it does not find stores nothing.
  Since #2335 a second `idle` transition of the same millisecond also beyond those 64 binds no case: the hub reads at most two such rows over all of the session's transitions (index `session_transition_idle`, `EARLY-STOP-TURN.md`).
- One case per turn end of a session (the unique index `early_stop_event_turn`): a report sent again, also under a new outbox sequence, stores nothing.
- A version of the rule the hub never wrote (`agent_hub.earlystop.rule.VERSIONS`) or an unknown kind is refused `request_invalid`; an older hub refuses the item (`outbox.rejected`), and nothing else changes.

## Hub decision: job `earlystop.decide` (only while the switch is on)
- From the hub's own state only, in this order, each a `final` with its reason:
  the session is its open task's newest main session and still runs on the device that reported the case (`task_closed`, `superseded` - also every subagent and a session moved to another device), rests at the reported turn end (`newer_turn`);
  no hosted orchestrator (`orchestrator`), no process analysis (`analysis`), no monitor (`monitor`), no mode whose turn rule `answer_turn_end` is false (`unanswered`: the coordinator mode while its machine drives an open pull request with a change for the task and handed the session a job after the reported turn ended, or no person ever instructed it,
  so that job, or the next one, continues the session; every other early stop of a task in that mode is decided like any other, ADR-1417 addendum "An early stop no job continues");
  not suspended, held by urgency or ended with a reason (`paused`), not stopped or interrupted by a person (`stopped`);
  no legitimate reason (`legitimate`: the moved-target check's - a booked completion or verdict since the turn began, a running test, a subagent at work - and an operation of the session that has not ended; until `contracts/changes/NO-HANDOVER.md` also a question, an approval or a `person.request`);
  an instruction of a person to count from - a delivered prompt, or text a person typed into the pane (`typed_prompt`) - (`no_person`); fewer than two continuations since that instruction (`limit`, with the count); after a continuation, an operation the session started since (`no_progress`, with the count).
- The decisions of one session's cases run one after the other under the session's transaction lock (`agent_hub.earlystop.store.SESSION_LOCK`), so the bound holds also for two decisions at the same time.
  The lock is tried and never waited for (#2335, ADR-2194 point 17): a decision that finds it held reads and writes nothing, and a later pass of the job decides the case.
  The job notes such a case in its memory, at most `agent_hub.earlystop.jobs.NOTED_MAX` (50), and its next pass decides the noted cases still undecided first, by their IDs and whatever their age (ADR-2194 point 18).
  Limits: a case skipped while the note is full, or noted before a restart of the hub, is decided only by a scan inside the job's two-hour window.
- Else `ordered` with the count; the device gets the hint `notice_now`.
- Audit `session.early_stop {case_id, step, reason, answers}` for every decision (`ordered` names the cause as its reason) and for the delivery.

## Notices: kind `early_stop`
- `GET /v1/device/notices` lists the hub's continuation only while the switch is on and only to the device that reported the case while the session still runs there; `POST /v1/device/notices/{id}` with `kind` `early_stop` records its delivery once.
- The listing reads again what the decision read for `paused` and `stopped`: a session held by urgency, stopped by a person or whose last turn a person interrupted since the decision is listed nothing.
- `line` is the hub's own sentence after the platform's prefix (`agent_hub.earlystop.texts.LINE`): an instruction of the platform, not of a person.
- The device hands it only to a session that is `idle`, never resumed from `suspended` for it, and only while, under the session's delivery lock, the session is still idle at the same turn and no instruction of a person waits (`IDLE_ONLY`); a waiting instruction is not handed first and followed by it, and it reports a lost delivery again (`REPORT_UNLISTED`), as for the kind `moved_target`.
  Since #2335 a guest of `WORK-THROUGH-HANDOVER` accepts it only while that turn is still the session's newest, and the device reports the outcome of that acceptance (`WORK-THROUGH-HANDOVER.md`); an older guest's registration stays the outcome.

## Runner version
- One raise file, `runner_raises/ADR-2194.json` in `agent_runner` and the same bytes in `agent_hub`, kind `rule` (ADR-1299, amendment of 2026-12-22); `MINIMUM` stays as it is (ADR-1932).
- The kind `early_stop` is gated by no runner version: the version of an unmerged raise file moves with every raise file develop merges first, so a number written for it never converges.
- The gate is the reporting device instead: only a runner that carries this change hands the rule to a guest and sends `session.stopped_early`, so the device that reported a case runs such a runner, and the continuation is listed only to it.
- A session that moved to another device since (a failover, a move) is listed nothing; a case not decided yet is `final` `superseded`.
- An older runner under the new hub hands no rule, reports no case and is listed no continuation, so it behaves as before; a runner of this raise under an older hub finds no `early_stop_rule_version`, hands no rule and is listed nothing.
- A runner downgraded on the reporting device within the list window would get the notice and leave it out as malformed (`agent_runner.notices.delivery.notice_of`: an unknown kind, logged `notice_invalid`); nothing else changes, and the continuation is not delivered.

## Compatibility
- Old runner, new hub: no rule reaches its guests, no case is reported, no continuation is listed to it.
- New runner, old hub: no `early_stop_rule_version`, so no rule and no case; an old hub would refuse `session.stopped_early`, which is never sent.
- Old guest, new runner: the runner sends the rule only to a guest with `WORK-THROUGH`.
- Switch off: no field in the device state, no route, the job reads nothing and no continuation is listed - the behaviour before the change.
  A runner drops its rule with the next device state; a session it started with the rule before keeps it until its next start, and a case such a session still reports is stored and never decided while the switch is off (the job reads only the last two hours when it is on again).
