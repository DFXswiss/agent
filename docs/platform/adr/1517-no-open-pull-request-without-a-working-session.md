# ADR-1517: No open pull request without a working session

Status: Proposed (2026-12-17); amends [ADR-320](320-hosted-orchestrator.md) §3 (two reads more for the orchestrator), [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) P4 (a third kind of the hub's notices) and [ADR-1299](1299-no-work-for-a-device-below-the-minimum-runner-version.md) (runner version 4).
Amended by [ADR-1490](1490-the-hub-supervises-unfinished-pull-request-work.md) §5: a head the supervision woke or escalated is skipped (section 5).
Amended on 2026-12-19 (section 6): orders repeat hourly, blockers are counted, and the urgency hold never pauses a task working on an open pull request; this amends [ADR-1148](1148-pause-tasks-by-urgency-when-free-subscription-quota-is-low.md) §2.
Amended by the [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addendum "The hand-back" (sections 2 and 3): a task in the working mode `coordinator` that handed a pull request back counts as a task without the mode for it.
Amended on 2026-12-21 (section 7): a head whose Review 2 names another model than the hub decides for its base is ordered at once, once per head, with a notice that names the model ([ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) decision 8).
Amended by the ADR-1882 amendment of 2026-12-23: a head whose Review 2 names the base's `review2_model` is not ordered for it when a task of the pull request fell back to that model (`openpulls.store.review2_due`).
Amended by the ADR-1882 second amendment of 2026-12-23: the same holds when a task of the pull request cannot start the preferred model at all, and a Review 2 due for such a pull request names the base's `review2_model` (`openpulls.store._unstartable`).
Amended on 2026-12-27 (section 8): who a pull request waits for stands only in the hub, never as a label or a text on GitHub, and no session records a wait.
Amended on 2026-12-28 (section 9): a head with a refused row of the test runs is told at once, with the rows and their reasons.
Amended on 2026-12-31 (section 10): a wake names the next step, none is given for a step only a person can take or after a person's stop, two wakes per state are the limit, which the task then shows, and a device that takes no notice is shown as unknown.
Amended on 2026-12-31 (section 11): a pull request the hub takes the base into is left alone meanwhile.
Amended on 2026-12-31 (section 13): the mode `coordinator` of a closed task counts for nothing, a pull request the hub drives for another open task is left alone, and one the hub no longer leads because the mode went off is ordered at once.
Amended on 2027-01-01 (section 12): the guard and the status of a task follow an event or a deadline by themselves, and the pass of every minute is the safety net.
Amended on 2027-01-02 (section 14): the prompt a conflict had already is the guard's first notice, and one notice names all due conflicts of a task.

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-76](../KONZEPT.md#e-76), [E-83](../KONZEPT.md#e-83), [E-88](../KONZEPT.md#e-88), [E-89](../KONZEPT.md#e-89)
- Deviates from DESIGN.md: no
- Summary: The hub guarantees for every open pull request of a core repository it links to a task that a session works on it, or that the hub keeps that the pull request waits for a person (section 8).
  An idle task is woken by the hub's notice, an ended or closed one gets a new main session from the hub, once more an hour later while nothing changes; then the task shows a person that the wakes changed nothing (sections 6 and 10).
  Behind the switch `open_pull_guard` (`src/agent_hub/features.json`).
  The hosted orchestrator reads which task answers for a pull request (`pr show`, `pr list`), and `task list --org` with a filter applied in the tool reads every task.

(Numbered after its pull request, `adr/README.md`.)

## Owner decision of 2026-12-17

The owner answered the orchestrator's finding that open draft pull requests of DFXswiss/agent stood still and no open task worked on them, in the owner's words: "das darf nicht passieren".

## Context

- On 2026-12-17 six open draft pull requests of DFXswiss/agent had no activity for hours: their authoring tasks were idle, and one main session was suspended after it ended its turn with "prompt this task once subagents start again".
- Earlier the same day about 17 pull requests stood still for about two hours: every `subagent.request` was refused with `workvm_unavailable`, the author tasks asked a question and their sessions ended; nothing woke them until a person did.
- The hub keeps the pull requests of the core repositories in the clear with their task links (`hub.core_pull`, `hub.core_pull_task`, [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)).
- The hub already starts sessions for a task on its own: HOT-51's attempts, the conflict watch ([ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md)) and auto-fix ([ADR-1088](1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md)).
- The hub hands its own texts to sessions as prompts of the platform (`GET /v1/device/notices`, ADR-1316 P4); a device writes no text and decides nothing.
- The hosted orchestrator could not map a pull request to its task: `pr show` and `pr list` were refused in a session (`not_in_session`), and `task list --org` read at most 20 pages of 50 tasks per workgroup before `--repo` and `--search`, which the tool applies, found anything (1,007 of 1,962 tasks).

## Decision

### 1. Who answers for a pull request

- Every open pull request of a listed core repository with a responsible task, by the rule of ADR-1137 §6 that the read routes answer (`agent_hub.pulls.tasks.responsible`), the first that applies:
  1. the task of the newest `created` link while it is open;
  2. else the newest open task with a link in a working role (adopted, pushed, rebased, resolved conflicts, asked);
  3. else the closed task of the newest `created` link;
  4. else the task its title names.
- A link by a read, a comment or a review names no responsible task: a reviewer is not the author.

### 2. The rule (`agent_hub.openpulls.store`, job `openpulls.sweep` every minute)

- A pull request is left alone while the hub keeps that it waits for a person (section 8; before 2026-12-27 a label `waits-for:<GitHub login>`).
- It is left alone while the task is open and in the working mode `coordinator` (its hub drives it; section 13), while an agent of the task works (a session of any depth in a running state, or an operation the session waits for), while the newest main session is `stopping`, and for ten minutes after it ended its turn or ended.
- Amended by the ADR-1417 addendum "The hand-back": a task in the working mode `coordinator` that handed this pull request back counts as a task without the mode for it.
  The same holds while its head adds nothing to its base (addendum "A draft without a change stands still for nobody"), here and in section 3.
- These rules hold for an open and a closed task alike, but for the working mode, which counts only while the task is open (section 13).
- Otherwise the hub orders once per pull request, head and session (`hub.core_pull_order`); since section 6 a notice and a start follow again an hour after the last one:
  - `notice`: the newest main session of the open task has ended its turn (`idle`, `suspended`); the device hands the hub's notice to it, which starts its next turn.
  - `start`: the task is closed, or its newest main session ended, or it has none; the hub starts a new main session with the reason `platform_open_pull`, reopening a closed task as a person's prompt does, and the notice goes to that session.
  - `gave_up`: a session the hub started for this head ended again without a new head; recorded once (no second start until section 6 made it hourly), and the task's attention shows the failed session to its owner.
- The close of the task does not hold the guard back: a person who no longer wants a pull request closes it.
  A person's stop of an open task does since section 10.
- Each order is audited `pr.unattended {pull_id, number, step}` on the task, with the hub as actor (`pull_id` the hub's row of the pull request).
- The device that hands the notice reports it delivered, audited `pr.unattended` with the step `delivered` and the device as actor.
- The reason `platform_open_pull` is one of `prompts.RETRY_REASONS` (the new session takes over the prompts its predecessor did not deliver), and the conflict watch never starts a session after one the guard started.

### 3. The notice (`agent_hub.notices.pull`, kind `pull`)

- The text names the pull request and its head, asks the session to bring it to its finished state or close it with a reason, and says that it waits for no person (section 8).
- It says that a refused subagent or work VM start is no reason to stop or to ask a person: the session asks again later and goes on with what does not need it.
- An undelivered order is handed only while it still holds: its pull request is open at the ordered head, waits for no person (section 8) and the hub drives it neither for its task nor for another one in the working mode `coordinator` (section 13); an order that no longer holds is never handed.
- Amended by the ADR-1417 addendum "The hand-back": an order of a task in the working mode `coordinator` that handed this pull request back still holds.
- The device's report `delivered` is taken in any state of the session, since the session starts its turn with the prompt before the device reports it.
- A runner of version 3 drops a notice of an unknown kind, so the runner of this release names the kind and the runner version becomes 4 (`agent_runner.sync.ws.RUNNER_VERSION`, `agent_hub.device.runner_version.MINIMUM`).

### 4. The orchestrator reads which task answers for a pull request

- `pr show` and `pr list` run in a session (`agent_platform.relay.SESSION_ALLOWED`): both only read (`GET`), which the hub and the runner already admit for the orchestrator's agent; `pr link`, `unlink`, `fix-conflicts` and `auto-fix` stay refused.
  Since [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) the session's deny-list `relay.SESSION_REFUSED` replaces that allow-list, and the hosted orchestrator runs every `pr` command its user may run.
- `task list --org` with a filter the tool applies (`--search`, a sealed field such as `--repo`, a custom field) reads every page of each workgroup's list (`agent_platform.sessions.filtered_here`); a list without one keeps its bound.

### 5. Amendment by ADR-1490: a head the supervision woke or escalated is the supervision's

- The owner's decision of 2026-12-17 (option A) keeps this guard and the supervision of unfinished pull request work of [ADR-1490](1490-the-hub-supervises-unfinished-pull-request-work.md) with both switches, and lets neither wake a session twice for one head.
- While the switch `pull_supervision` is on, the guard leaves a pull request alone at a head for which the supervision of any task has a `woken` or `escalated` row naming that pull request's row at exactly that head (`hub.task_supervision`), whatever row is that task's newest; the step is `left` with the reason `supervision`, and no order and no audit row is written for it.
- Any task, not only the responsible one: the supervision wakes the task that moved the head after a person's input, which may be another task than the one that created the pull request (section 1).
- The skip is per head: a new head is decided again, unless the supervision woke or escalated that head too.
- The guard reads those rows only under the pull request's lock (`PULL_LOCK` of `agent_hub.supervision.facts`, a transaction-level advisory lock keyed by the pull request's row), which it tries after the task's row and never waits for; the supervision takes the same lock before it reads the guard's orders, so two decisions of one pull request for different tasks never both wake a session.
  A held lock makes the step `busy`, decided on the next pass; ADR-1490 §5 describes the lock order and the converse rule of the supervision.
- With the switch `pull_supervision` off the guard reads no row of the supervision and acts as this ADR describes, whatever rows exist.
- With the switch `pull_supervision` off the guard takes no lock of the pull request (`PULL_LOCK`) either.

### 6. Amendment of 2026-12-19: again, counted, never paused

The owner repeated the order three times on 2026-12-19: "jetzt sicherstellen dass zu jedem offenen agent repo pr auch effektiv eine session wirklich am arbeiten ist".
Observed that day: prompts to suspended sessions stayed in the queue, and the quota pause of [ADR-1148](1148-pause-tasks-by-urgency-when-free-subscription-quota-is-low.md) held tasks with an open pull request.

- **Again**: the guard no longer stops after one order per head.
  A session that ended its turn again gets the next `notice` once the last notice or start of that session was handed `REPEAT_AFTER` (one hour) ago; an undelivered one is never ordered twice.
  A task whose started session ended again gets the next `start` one hour after the last start; `gave_up` stays recorded once per head and the owner still sees the failed session.
- **Counted**: a pull request the guard leaves alone because it waits for a named person is recorded once per head as the order `waits`, and one without a responsible task as `no_task` (`hub.core_pull_order`, no session; `no_task` also without a task).
  Each is audited `pr.unattended` with that step: on the task for `waits`, on the pull request's row (target kind `core_pull`) for `no_task`, so the blockers are counted by `list_audit` and never hidden.
- **Never paused**: while `open_pull_guard` is on, the urgency rule holds no main session of a task that works on an open pull request of a listed, coordinated core repository waiting for no person (a link by the title or in a working role, `openpulls.store.works_on_open_pull`).
  The lookup is asked only where the rule would hold, after the hosted orchestrator's, and an open hold of such a session ends with the cause `open_pull` (`session.urgency_released`).
  The quota pause is what kept suspended sessions from taking their prompts, so this exemption also lets those prompts be delivered.
- Not covered still: the hub cannot open a task for a pull request without one, since a task's title and prompt are sealed for the hub; such a pull request is counted (`no_task`) for a person's orchestrator to capture a task.

### 7. Amendment of 2026-12-21: a head whose Review 2 names another model

The amendment of 2026-12-21 of [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) (decision 8) gives the guard one more ground of its own.

- A head is due when the merge gate refuses its own Review 2 with `review2_model` (`openpulls.store.review2_due`): the hub now decides the base's preferred Review 2 model, and the Review 2 record the gate counts names another model, read by the reader.
- That record is the newest valid Review 2 record of the pull request's author at the head (`hub.core_review`), and it must not block the merge: no defect, or defects with `blocks_merge` false.
- Review 1 is not read, since such a head needs a new Review 2 whatever Review 1 says.
- A Review 2 of an earlier head the gate counts over Markdown-only commits, and an `n_a` Review 2 of a Markdown-only pull request, are no ground: the hub keeps no commits or changed files of a pull request (the limits of the ADR-1882 amendment).
- After the rules of section 2 that leave a pull request alone, the guard orders such a head at once and once per pull request, head and responsible task, without waiting for `REPEAT_AFTER` after an earlier order of the head.
- It orders a `notice` to the newest main session whose turn has ended, unless a notice of the head still waits for that session undelivered.
- It orders a `start` of a new main session for a closed task or one whose session ended, also after a `gave_up` of the head.
- The order keeps the model (`hub.core_pull_order.review2_model`), which marks the once, and the notice names it and asks for a new Review 2 of exactly this head with it; the hourly repeats of section 6 name it as well while the head stays so.
- The notice keeps the kind `pull`, so no runner version is raised for it.

### 8. Amendment of 2026-12-27: a wait for a person stands only in the hub

- The platform writes nothing on GitHub about who waits for whom: no label, no comment and no line of a pull request's text.
  GitHub carries what is about the code; the communication between people and agents happens on agent.dfx.swiss.
- The wait is a row of the hub (`hub.pull_person_wait`, `agent_hub.personwaits`).
  The hub filled the table once from the labels `waits-for:<login>` it kept of the pull requests that are not merged, so no hold was lost and none was added.
- Every reader reads that row: this guard, the holds of Ready and the merge ([ADR-695](695-auto-merge-per-task-and-pull-request.md)), the coordinator, auto-fix and the situations of a task.
  A label `waits-for:<login>` that somebody sets on GitHub holds nothing.
- A person ends a wait with the pull request's auto-merge setting `on` or `inherit`, and holds a pull request with the setting `off`.
  The setting belongs to a link of the pull request, so the wait of one that no task names ends once a task links it and a person sets it there.
  This holds in a repository the hub reads only for the overview as well: the wait holds nothing there, but a task's situation names it.
- No session starts a wait, since a session waits for no person ([ADR-2911](2911-sessions-ask-nothing-open-steps-for-a-person.md)).
- The hub refuses every operation of a session whose labels name `waits-for:<login>` with `label_forbidden` (`agent_hub.operations.labels`, check H3a), whether it adds the label or keeps it.
  Its runner names the fact, since the labels are sealed for the hub; the answer tells the session to leave the label out and to do the work.
  A runner from before #3317 does not name the fact, so the hub refuses its operations that can set labels with `runner_outdated` until its device is updated.
- The labels that already stand on open pull requests hold nothing any more; an update of the labels that leaves them out removes them.

### 9. Amendment of 2026-12-28: a refused row is told at once

- While the hub refuses a row of the test runs a pull request ignores ([ADR-3374](3374-a-new-ignore-of-a-test-row-names-its-repair-task.md)), nothing merges its head and no check on GitHub is red for it, so the session waited for a merge that never came.
- A row the task was not told of goes to a main session whose turn has ended without the ten minutes of section 2 and without the hour of section 6.
  A task that is closed or whose session ended gets its new session for such a row without that hour.
  The ten minutes hold there, because the hub's other restarts come first and a person who closed the task may still close the pull request.
  The supervision's skip of section 5 does not hold for it, since the supervision tells no row; every other rule of section 2 holds.
- Each order keeps a mark of every row that was refused when it was made (`hub.core_pull_order.refused`, #3801).
  So a row refused only after a notice of the head, or then for another reason, is told at once as well, and the same row is told again only by section 6.
  While an order of the head still waits for its session, no second one follows: its text is made when it is handed and names the new row too.
  The `covers` of the notice carry the marks of the rows its text names or counts, and the device's report of the hand-over gives them back, so the order keeps exactly the rows its session got (#3872).
  A row refused after the hand-over is told also when that report was lost first.
  A notice whose session ended before it was handed told nobody, so its rows count as not told.
- With its first notice or start for a head the supervision woke a session for, the guard leads that head (section 6), because the supervision takes no case for a head the guard ordered for (#3852).
- Each notice names at most ten refused rows with their reasons and the number of the rest, as the kept facts of exactly this head have them when it is handed, and how to repair them.
- An entry the hub could not read yet is not told: the hub reads it again.
- The notice keeps the kind `pull`, so no runner version is raised for it.

### 10. Amendment of 2026-12-31: the next step, a person's stop and the limit (#4684)

Observed on 2026-12-30 and 2026-12-31 in the audit rows `pr.unattended`: a finished release was told five times although only a person may merge it, an unchanged head was told again after each answer, and a head other people moved was told once per head.
Nobody saw that these wakes changed nothing.

- **Whose**: this section holds only for the platform's own pull requests (`openpulls.store.Pull.own`): one the platform's App opened, or one opened from the confirmed GitHub account of a merge owner of the organization.
  The merge owners are the audited setting `hub.org_merge_owner` ([ADR-695](695-auto-merge-per-task-and-pull-request.md), `automerge.owners.AUTHOR`), so no login stands in the code.
  One of any other author, and one of an account nobody confirmed, keeps sections 1 to 9 as they were: the hourly notice with its general text, without a limit.
- **The next step**: the guard reads who acts next from the row the hub keeps of every open pull request (`hub.core_pull_shown`, `agent_hub.openpulls.wakes`), only while that row describes the pull request as it is now.
  The order keeps the first open step (`hub.core_pull_order.next_step`), its audit row names it, and the notice says it in words.
  While the row is outdated the guard orders nothing, since the hub works it out again within seconds; an order then would use up a wake for a step a person has or that runs.
  A row whose passes see it outdated for ten minutes (`GUARD_AFTER`) holds nothing back any longer: then, and without any row, the notice keeps its general text.
- **The order of the steps** is the one of the repository's rules (`wakes.STEPS`): what needs a new head, Review 1, the light checks, the heavy runs, their rows, Review 2, Ready.
  The heavy runs and their rows are steps of their own, read from the kept facts of exactly the head.
  A review that is not due is named nowhere, neither here nor on the page "Pull Requests" (`pulls.shown`): none of a release, and no Review 2 where the merge rule lets it follow the merge and the hub merges by itself (`selfmerge.review2_after`, as the merge decides it).
- **Only a person can take it**: the guard orders nothing; the task already shows the person's merge.
- **It runs**: while a check, a review, an operation or the hub's own merge runs, or the next step waits for a result (the light checks, which start by themselves, the judgement of its rows, GitHub's merge state), the guard orders nothing for at most an hour; what runs longer counts as lost.
  The age of a check run is that of its own start.
  Every other age counts from the first pass of the guard that saw exactly this wait at this head (`hub.core_pull_wait`): another head or another awaited thing starts it anew, and so does a wait that ended and comes back.
  A push to the base moves none of these times, although it moves the newest change of the pull request (`hub.core_pull.changed_at`).
  It also sends a finished head back to GitHub's merge state, so that state, Ready and the merge by the hub count as one wait.
  The task's last turn says nothing of it, so a task that rests for days is not woken for a step that began just now.
  A pull request that was closed and opened again starts its wait anew, since no pass looked at it meanwhile.
- **Its merge is held**: the hub keeps the condition that holds the merge of a finished head (`hub.core_pull_shown.merge_hold`).
  One the hub meets by itself (`wakes.HUB_HOLDS`: it has yet to judge, read or assess the head again, or carries out another merge into the base) counts as running, for at most an hour as well.
  One only a person ends (`wakes.PERSON_HOLDS`: the merge freeze of the base) is the person's step, so the guard orders nothing.
  Every other one is the session's: its notice names the condition as it is when the notice is handed.
- **Before it is handed**: a device may take a notice long after it was ordered, so the same judgement is asked again when it is listed and by every pass (`wakes.offer`).
  An order whose step was done meanwhile, whose next step a person has or for which something runs is not listed.
  The next pass retires it (`hub.core_pull_order.retired_at`, audited `pr.unattended` with the step `retired`), so the step that is open then gets a notice of its own.
  The same pass retires the orders of a resting session whose task has a subagent or an operation at work, whose base the hub takes in, or which a person stopped.
  A retired notice woke nobody: it counts neither as a wake nor as told, and for the silence of the device only when it was on offer for ten minutes (`GUARD_AFTER`).
  A retired `start` always counts as a wake, whether its text was handed or not, since its session ran; what the comment of migration `20270101090000_core_pull_order_retired` says of no wake holds for a notice alone.
  The listing writes nothing, and a device that had fetched the notice a moment before still reports it delivered; then it counts.
  The runner keeps that open report with the prompt and sends it until the hub took it, listed or not, also after a restart (#5303, [05-runner.md](../spec/05-runner.md)).
  An older runner forgets it once the order is no longer listed, and goes on working with this hub: the minimum runner version stays.
  An order is taken back and recorded by the task it was made for (#5303).
  When another task becomes responsible for the pull request at the same head, the next pass retires the orders nobody took yet of the former one, also while the new one works or the pull request waits for a person, and audits them on the former task.
  This holds for the pull requests of every author, since otherwise both tasks get the same work.
  One transaction retires at most 50 of them (`store.FORMER_LIMIT`), since it holds the global audit lock for which every other writer waits (#5547).
  While more are left, the pass orders nothing for the pull request and decides it again about a second later, so the new task gets its order only after the last of them is retired.
  The job `openpulls.step` repeats it also while the new task works (section 12).
  What the guard orders next asks only what the responsible task was given: the starts, the refused rows (section 9) and the model of a new Review 2 (section 7) told to another task do not count for it.
  `gave_up`, `waits` and `no_task` stay once per head, and so does the lead of the head between guard and supervision (section 5).
  What a hub of an earlier release does with a retired order stands below ("A hub from before the retirement").
  While the stored step is outdated, or the end of the work waits again after a push to the base, an order of that end is only kept back: the same step follows, so a busy base does not replace it each time.
  When it is on offer again, the pass that follows the event or the deadline tells the device with the hint `notice_now`, as every pass does while the notice is on offer and not taken (amendment of 2027-01-01, rule [E-105](../KONZEPT.md#e-105)).
  Before, only a new order sent the hint, so a notice kept back while the device asked waited for the device's own tick of up to two minutes.
  Not chosen: a hint only when a pass sees the wait end, since a short wait may begin and end between two passes, and only the device's request met it.
- **It waits**: while the main session goes on by itself at a known time (model quota, GitHub's quota, the repetition after a model error), the guard orders nothing until then.
  A session suspended for model quota without a known end is left alone while the attention record of its task names that wait.
- **Stopped**: after a person stopped the newest main session of an open task or interrupted its last turn, the guard orders nothing until the next turn a person starts.
  A closed task is still taken over (section 2).
- **The limit**: a state is the open step of a pull request since the newest input of a person to the task or since the task last pushed work of its own, whichever is later.
  A head somebody else moved, a rebase, and a push that brings nothing but a merge of the base start no new state while the same step is open.
  A push after a rebase is work, and so is one after a merge of the base when the task made more than the one commit of that merge since its head before.
  Limits, from what the hub stores of a commit: a repair inside the commit of the merge does not count, and a commit the task made in another repository meanwhile does.
  One state gets two wakes (`wakes.MAX_WAKES`), the number of ADR-1490, and all steps together six (`wakes.MAX_TOTAL`), so steps that take turns end as well; then the guard records the order `limit` once, audited `pr.unattended` with the open step.
  Only wakes of this rule count, which are the orders that keep a step, or `unknown` where the hub knew none (`wakes.UNKNOWN`): the hourly notices from before the release have neither, and would have ended the wakes of a task at once.
- **Shown**: while `limit` is the newest order of an open pull request of the idle task, its attention record is `blocked/pulls_unfinished` ([ADR-076](076-situation-view-and-attention-categories.md) rule 6).
  It ends with a person's input, work the task pushed, another wake, the end of the pull request, or once no agent has the next step.
  When an agent has the next step again and none of the others happened, it is shown again, also on a failed task.
  A closed task shows nothing, so the guard opens it again for its `limit`, without a session; when a person closes it once more, it stays closed.
  A failed task keeps the reason of its failure and shows beside it that its wakes are used up (`attention_row.pulls_unfinished`), since otherwise nobody sees that no further session starts by itself.
  A failure that already waits for a person's decision, as used-up credit does, names that decision alone.
- **A silent device**: a notice the session's device did not take within an hour woke nobody, so it does not count as a wake.
  The silence begins with the latest of the first notice the device did not take since it last took one, the end of the session's own wait, the end of its last turn and the last time the pull request was opened again.
  While a pull request is closed, its notice is not on offer, so that time says nothing about the device.
  That first notice may be one of an earlier head, so a head somebody else moves does not start the silence anew; the record shows only an order of the present head.
  The notice of the present head is on offer for ten minutes (`GUARD_AFTER`) before the silence is recorded, so a device that is back takes it first.
  The time a wait kept the notice back does not count towards these ten minutes, and the times between such waits count together, so a busy base does not start them anew with every push.
  The word that the hub stopped leading (section 13) stays on offer also during such a wait, but it counts here like every other notice: a device must have had ten minutes to take it, so its silence may be recorded later than the hour and only once the wait is over or no person has the step any more.
  The row of the wait keeps when the last wait ended (`wakes.FREE`) and how long the notice was on offer before (`offered_seconds`); a new notice starts both anew.
  The guard records it once per silence and head as the order `unheard` with that beginning (`silent_since`), audited `pr.unattended`, and the attention record is `blocked/pulls_unheard` since then: whether the agent still works is unknown.
  The hub derives the state word `unknown` for it, never `failed`, so page, CLI and API say the same, and `diagnose` names it as a finding instead of a running task.
  It wakes no hosted orchestrator, since none of its events says unknown; the next pass by its schedule reads the state.
  It ends once the session works again or the notice was handed; a device that is silent again after such a turn is recorded again.
- **Review 2 of another model** (section 7): the notice of an own pull request names first the open step that comes before Review 2 (`wakes.BEFORE_REVIEW2`), and Review 2 runs at the head that follows from it.
  While such a step or the merge runs, or a person has the next step, this order waits as well.
- A refused row the session was not told of (section 9) and the first order of section 7 are given beyond the limit, each once, and count as wakes.
  They are beyond the limit alone: for a person's step and for what runs they wait as every other order does.
- **No wait as work** ([E-106](../KONZEPT.md#e-106)): the section adds no state of a task or a session.
  The `limit` is a wait for a person.
  Page, CLI and API read it from the one stored attention record, which holds its category, its reason, the reference to the main session and `since`, the time the record entered its category.
  The open step and the time of the order stay on the order (`hub.core_pull_order.next_step`, `ordered_at`) and in its audit row; the record does not name them.
  The guard asks for the open pull request and for what runs, never for the task state `idle`, so it still fires once a waiting task has a state of its own.
- The decision needs neither the working mode `coordinator` nor the switch `pull_supervision`; rule 5 (section 5) holds unchanged.
- The pass of every minute stays (since section 12 as the safety net), with one read by keys more per own pull request, a write of one row when its wait changed or a notice was ordered, one indexed read more for a task that may be woken, one of its orders on offer and one more when a wake is due.
  The listing of a device's notices asks two statements more for all of its orders together.
- **Locks**: `hub.core_pull_wait` names its pull request without a foreign key, because the check of one locked the row of `hub.core_pull` while the guard waited for the audit lock, and the registration of a review record takes those two the other way round.
  Before it reads anything, a decision takes the turn of its pull request, an advisory lock that is tried and never waited for, so of two hubs that pass at once the older view never overwrites the newer one.
  Every decision waits for a lock only for a moment; one left over is rolled back whole and comes first in a pass that follows soon ([ADR-4716](4716-the-mirror-runs-in-a-process-of-its-own.md) section 7).
- **A hub from before the retirement** (amendment of 2027-01-01, replaces an earlier one of that day): code from before the migration `20270101090000_core_pull_order_retired` does not read `retired_at`.
  While it serves devices on this schema, as in a deployment that starts the hubs one after another, it listed a retired order as well as the one that replaced it, and the session could get both.
  Every release finds the orders of a device by `session_id`, so the retirement moves that session to `retired_session` (migration `20270101222500_core_pull_order_retired_session`, which does the same for the orders retired before it).
  No release lists an order retired so, and at most one order per session and head is on offer.
  Whether that holds depends on the release of the guard that retires the order and on the one of the hub that lists it (correction of 2027-01-02, #5547):
  - A guard of #5420 or later: it holds for a listing of every release.
  - A guard of #4958 or later and before #5420 sets `retired_at` alone, also after that migration: it holds for a listing of #4958 or later, which asks for `retired_at`.
  - The same guard and a listing from before #4958: it does not hold.
    That listing hands the retired order as well as its replacement, until either is delivered or the head changes, and no later pass moves the session, since a pass retires only what is not retired yet.
  - A guard from before #4958 retires nothing and gives no second order while one is not taken, so at most one is on offer, which may name a step that is done.
  The third case needs three releases at work at once: one from before #4958, one between the two and the present schema.
  A deployment that replaces one release by the next never has it, so nothing in the code repairs it.
  The order keeps its kind, its head, its step and its session, so nothing of the record is lost.
  A late report of it at the present hub finds the session there, moves it back and counts, and the silence of the device counts as before.
  Limits, only while the older code serves a device: it answers a late report of a retired order with `404`, which the device takes as told, so that one wake is not counted.
  It also does not see a retired order as the newest one of the session, so it can show a silent device as not silent until the next order.
  Not chosen: to mark a retired order as delivered, since the record would name a delivery that never was, the older code would count it as a wake, and a late report would no longer count.
  Not chosen: to change its kind or head, since a retired `start` would no longer count as the start of its head.
  Not chosen: to give the replacement the row of the retired order, since both would have one prompt ID, and a late report of the old text would count for the new one.
  Not chosen: a trigger or a row policy of the database, since a column every listing already asks for is enough.
- Not chosen: a second supervision beside the guard, since two mechanisms would wake one state twice, and a longer pause between endless wakes, since each one still starts a model turn that changes nothing.

### 11. Amendment of 2026-12-31: a pull request the hub takes the base into

- The hub takes the base into a finished pull request that is only behind ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 4, "The base is taken in"); no session has anything to do for it.
- So the guard orders nothing while the base merge holds its place, or while the pull request's merge request waits with `base_taking`, `base_place`, `base_session` or `base_unread` (`merging.basetake.leads`, rule 6 of `agent_hub.openpulls.store`).
- It orders as before once the hub does nothing more by itself: with `base_unconfirmed`, after a request that ended for the base, and after the 30 minutes of the place.
- A refused row of the test runs (section 9) is told all the same, since no base merge repairs it.
- The rule holds for the pull requests of every author and is asked before section 10, after the rules of section 2, so it costs no statement for the pull requests those leave alone.

### 12. Amendment of 2027-01-01: the event and the deadline act, the pass is the safety net

The pass of every minute was the way by which a change reached the guard and the status of a task, against rule [E-105](../KONZEPT.md#e-105): the end of a check at a resting task waited for it, and a closed pull request left the shown limit standing until the recheck.

- **Events**: each is noted after its commit for the job `openpulls.step` (`agent_hub.openpulls.noted`), with the notes of the coordinator's step ([ADR-3487](3487-a-finished-pull-request-is-decided-at-once.md)), one entry in memory and no statement.
  They are a delivery or a review record of a pull request, also its close and its merge (`pulls.told.announce`), the facts of its newest change (`automerge.hubfacts`), a stored next step that changed (`coordinator.nextstore`), and the end of a turn or an operation (`session.rested`, `operation.finished`).
- **Deadlines**: a decision that ends with the time alone says when (`store.Step.due`), for example ten minutes after a turn or an hour after a wake, and the job comes at that time.
- **The pass**: one read by keys says what the noted pull requests need, and a pull request whose task works needs nothing more, except the repetition of a decision that was left over.
  For a resting task the pass makes the hub's decision anew, brings the status up to it (`attention.jobs.follow`), works out the next step and lets the guard decide.
- **Facts first**: the guard waits for the facts of the newest change, whose build is an event of its own, for at most ten minutes (`GUARD_AFTER`); until then the hub may take the next step itself.
  Every build of changed facts notes its pull request, whatever the working mode of its task.
  A lock or a failed read at the end of the ten minutes does not start them again, and a pull request the hub builds no facts of is not waited for.
- **Bounds**: a pass takes at most 50 pull requests and 50 tasks, and the next one follows at once with the rest.
  A part of a pass that fails is logged and costs the other decisions nothing.
  A pass of `openpulls.sweep` takes at most 500 together, those a lock left over first.
- **The safety net**: `openpulls.sweep` and `attention.recheck` still run every minute and log a warning with the pull request or the task for what they had to correct, since an event or a deadline should have brought it.
  The first round of a new process is none: notes and deadlines live in memory, and that round decides every open pull request and sets the deadlines again.
  It begins within seconds of the start and takes one page a pass, at most 500 with those a lock left over, a pass every minute.
  With up to 500 open pull requests the first pass decides them all, and each further 500 take one pass more: of 1,200 the last ones are decided about two minutes after the first (correction of 2027-01-02).
  A pull request whose facts are still to come waits for them in every pass without a deadline of its own, so a restart or a second hub wakes no session too early.
- **Without an event** stay the status of a pull request outside the core repositories and a wait whose end a runner never reported: the minute pass corrects them, and the warning names the first ones.
  What the hub works out from several rows, such as the place in the merge queue, reaches the guard with the pass of `coordinator.next_steps` every five seconds.
- A decision waits for a lock only for a moment; one left over comes first in a pass that follows soon ([ADR-4716](4716-the-mirror-runs-in-a-process-of-its-own.md) section 7).
  The task is only tried; while another writer holds it, the decision alone is repeated a second later.
- Not chosen: a shorter interval of the pass, since it stays a timer and reads every open pull request each time, and a decision inside the write that changed something, since that write would then wait for it.

### 13. When the hub stops leading a pull request (2026-12-31)

- The working mode `coordinator` counts only while the task is open: the hub drives nothing for a closed task, so its open pull request gets the start of section 2 also while the mode's row is still on.
- While the hub drives the pull request for another open task in the mode, because the responsible one is closed or out of the mode, the guard leaves it alone (`coordinator.store.driven_by_other`) and hands no undelivered order of it.
  So the responsible task is neither told that it leads nor opened again beside the hub's jobs; once the other task leaves the mode or is closed too, the rules here hold again.
- When the mode goes off, the first order of each pull request the machine drove for the task waits neither for the ten minutes of section 2 nor for the hour of section 6 (`openpulls.store._left_by_hub`).
  A person's wait, a running session, a running operation, the session's own wait and a person's stop still leave it alone.
- For an own pull request of section 10 the notice to a session whose turn has ended is given like one of a refused row: whoever has the next step and beyond the limit, once, and it counts as a wake.
  It does not wait for the base merge of section 11 either, as a refused row does not.
  Nor does it wait for an outdated next step, since the switch-off itself changes that step; its notice then names none.
  When another task becomes responsible before a device took that order, section 10 retires it; it told nobody then, so the next task the hub stopped leading it for is told at once.
  One that no device took yet and that names a Review 2 model the head no longer needs is retired too (`openpulls.store._retire_words`), and the same decision orders it anew with the right model or without one.
- The start of a new session, of a closed task or one whose session ended, only comes without the hour of section 6.
  A new session never believed that the hub leads, so section 10 holds for it as for every start: none while only a person has the next step, while something runs, while the stored step is outdated for a moment, or beyond the limit.
  The base merge of section 11 does not hold it back either.
  Once a session has the next step, the start follows without the hour.
- **No silence while the hub leads**: an order that waits while the hub leads the pull request is not listed, so no device can take it.
  The silence of section 10 therefore begins at the earliest at the end of that lead: when the mode of the task, or of another task the hub drove the pull request for, went off, or that task was closed (`openpulls.store._lead_ended`).
  It is read by keys, and only where the order `unheard` would be recorded.
  Limit: no row keeps when a hand-back or a head without a change ended a lead, nor the end of a lead before the mode went on again.
- The notice of that order says first that the hub no longer leads the pull request and the session leads it itself again.
- The job `coordinator.step` decides such a pull request within a second (`openpulls.jobs.owed`): after the switch-off, after the end of the turn or operation it waited for, and after another task that drove it left the mode or was closed.
  An order that waited while the hub drove the pull request for another task is told to its device again then.
  The interval of `openpulls.sweep` stays the safety net.
- The rules of the switch-off are in the [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addendum "The way back".

### 14. A conflict that was told, and one notice for all of them (2027-01-02)

- A conflict has a prompt of its own: the order of [ADR-1088](1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md) or the notice of the conflict watch ([ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md) section 7).
  There is one per pull request and head until a clean read.
- For an own pull request of section 10 whose next step is the conflict, that prompt counts as the guard's first notice.
  The guard orders none beside it, and its own follows one hour (`REPEAT_AFTER`) after the prompt reached the task, or after it was ordered when no device took it.
- A conflict nobody was told of yet has the ten minutes of section 2 for its prompt; then the guard tells it.
  That notice is the conflict's prompt then: the conflict watch and auto-fix count it as told, and a later first read of the watch does not take it from the offer.
- No commit of the base moves either time.
- What a session was told of an earlier head is no prompt for the present one and holds nothing of it back ([ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md) section 7).
- The hour is the interval of section 6, counted from the time the session took the prompt and not from its order, and the limit of section 10 holds as before: after it the task shows the pull request to a person.
- The notice of a conflict also orders, in the same transaction and by the same rules, the notices of the task's other own pull requests whose conflict is due, at most 25 (`OTHERS_MAX`).
  The device gets them as one prompt that names all of them, and its `covers` holds each stored notice.
  The listing groups the notices of a task first and applies its limit to whole groups, so no prompt names a part of them.
  The others are read before the global audit lock is taken (`store._others_due`), each under its own turn; under the lock the guard asks again only what another holder of that lock may have changed, and it writes their audit rows with one append.
- The reminders of the conflict watch for pull requests outside the core repositories end by the rule and the numbers of section 10 (`wakes.used_up`), and their end shows the task the same way (`wakes.reminded_out`), as does a reminder no session took.
- A task that also has a told conflict outside the core repositories gets one reminder for both kinds, the conflict watch's ([ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md) section 7).
  The guard waits for it until ten minutes (`GUARD_AFTER`) after it is due and then gives its own notice (`contexts.watch.guard_waits`).
  Once a session took that reminder, the guard keeps it as a delivered notice of each core pull request it named (`openpulls.store.reminded`), so it counts for the hour and for the limit; not of one whose head moved since the reminder was made.
  A notice of the guard for a conflict holds the watch's next reminder back for an hour in the same way.
- A conflict that becomes due within the hour after such a prompt waits for the next one, so a task hears of its conflicts once an hour and not once per pull request.
- Nothing of this pauses or limits a session: a task that works is left alone as in section 2.
- Not chosen: a second timer in the conflict watch for these pull requests, because the guard already knows whether the task works, waits or was stopped.

## Consequences

- An open pull request linked to a task stands still for at most about ten minutes, unless the hub keeps that it waits for a person, a person stopped the task, a step of it runs, only a person can take its next step, or the limit of section 10 is reached and shown.
- The hub deletes nothing (E-66): the orders stay, an overwritten row is kept by `hub.keep_row()`.
- The release raises the runner version: its runners are released before its hub (`docs/platform/runbooks/platform-release.md` §1.2).
- Not covered: a pull request of a repository that is no core repository, and one whose task the hub cannot read from a link or its title.
