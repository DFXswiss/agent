# ADR-1490: The hub supervises a session that stops with unfinished pull request work

Status: Proposed (2026-12-17).
Amends [ADR-076](076-situation-view-and-attention-categories.md) (the attention reason `blocked/pulls_unfinished` of rule 6), [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) P4 (the notice kind `supervision`) and [ADR-1517](1517-no-open-pull-request-without-a-working-session.md) (its guard skips a head the supervision woke or escalated, section 5).
Amended by the addendum of 2026-12-21 of [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md): a Review 2 counts only with the model the approval policy requires for the base (section 1).
Amended by the [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addendum "The hand-back" (section 2): a task in the mode `coordinator` is decided as a task without the mode for the pull requests the mode handed back to it.
Amended on 2026-12-31 by the [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addendum "The way back" (section 2): a pull request the hub drives for another open task in the mode is left out.
Amended by [ADR-4685](4685-the-end-or-the-loss-of-a-step-wakes-its-task-once.md) (section 2): the hub also decides a task whose attention record is `blocked/wake_undelivered`.

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-76](../KONZEPT.md#e-76), [E-88](../KONZEPT.md#e-88), [E-89](../KONZEPT.md#e-89)
- Deviates from DESIGN.md: no
- Summary: Behind the feature switch `pull_supervision`, the hub wakes a main session once when it ended its turn normally while a pull request its task changed after the newest input of a person lacks a clean Review 1 or Review 2 of its current head.
  When that wake does not finish the work, never reaches the session, or a third case comes under the same input, the hub shows the task as `blocked/pulls_unfinished` instead of "waiting for the merge".
  The hub decides from its own state only, never from the text of a prompt or an answer, and never from an open draft alone.

(Numbered after its pull request, `adr/README.md`.)

## Context

The incident of 2026-12-17 (task `01a27edc`, read from its audit rows):

- 16:20:23 UTC: a person ordered the session to fix the conflicts of two activation drafts and to run their tests and reviews, without merge or deployment.
- 16:20:46: the session pushed the app draft; 16:21:18 it opened the backend draft that replaced an obsolete one, 16:21:35 it resolved its conflicts, 16:22:06 it pushed it.
- 16:21:58 to 16:22:14: a conflict notice of the platform woke the session for one more turn (`working` with the reason `platform_prompt`).
- 16:22:14: the turn ended normally (`session.idle` without a reason, the guest's `Stop` hook); its last answer said that both drafts were free of conflicts and that the reviews and tests of both were still to do.
- 16:23:57: two feature pull requests of the task were reported merged (`pr.outcome`).
- No `session.control` stop or interrupt, no question and no approval: nothing a person did held the session.
- Nothing woke the session until a person wrote again at 16:31:41; meanwhile the task showed `needs_decision/merge` ("waiting for the merge"), because it had open pull requests, although both were unreviewed drafts.

Why nothing woke it:

- The platform wakes a session that ended its turn only for a few causes: an operation that answered `pending` becoming final, the end of a subagent's turn (#886), a conflict (ADR-608, ADR-1088), an obligation of a merged pull request (ADR-1153), a job of the working mode `coordinator` (ADR-1417), and the answer of ADR-497 to a turn that names a moved target branch.
- None of them applies to a turn that ends normally with the instruction's review work outstanding on pull requests that have no conflict and were not merged.
- The coordinator mode drives exactly this process, but only for a task a person switched it on for, and only for one pull request of the task.
- The attention rule 6 derives `merge` from any open pull request of the task, whatever its review state.

## Decision

### 1. The facts

The hub reads only its own tables (`agent_hub.supervision.facts`):

- The newest input of a person, as the attention record reads it (`agent_hub.attention.store.person_input`): a prompt event or a turn a person typed into the pane.
- The newest main session and its normal turn end: its newest `idle` after its newest `working` that has no reason.
  The guest's `Stop` hook ends a turn so; a credit, budget or quota pause, a cut of the device and a failure carry a reason, and a person's stop ends the session (`stopping`, `stopped`).
- A stop or an interrupt of a person (`session.control`), read as the failover reads it (`agent_hub.sessions.failover.held`).
- The attention record, derived at the decision (`agent_hub.attention.derive`).
- The pull requests of the hub's state of the core repositories (ADR-1137) that the task changed after the newest input of a person: a link of the task (`hub.core_pull_task`) with a role that moves the head (`created`, `pushed`, `resolved_conflicts`, `rebased`) at a later time.
  A link the task only read, commented or reviewed, a link by the title and a pull request changed only before that input are not taken: an open draft alone is never work.
  A merged or closed pull request, a release pull request and a head in a conflict GitHub reports for it are left out; the conflict has its own rules (ADR-608, ADR-1088).
  A conflict stored at the current head that is not current (`hub.core_pull.mergeable_current` false) is no answer either way: every push to the base sets that flag false for all its open pull requests until GitHub answers again (`agent_hub.pulls.handoff`).
  Such a head is never taken for a case; it holds the decision (section 2, `Pull.conflicted`).
- The newest Review 1 and Review 2 record of each such head (`hub.core_review`); a head lacks its reviews unless both are `no_defect`.
  Amended by the ADR-1417 addendum of 2026-12-21: where the approval policy names the model of Review 2 for the base, the newest Review 2 record counts only when it is of that model or invalid, and no older one stands in for it (`supervision.facts.review2_of`, ADR-1153 decision 3), so a head whose newest Review 2 is of another model lacks its reviews.
- Only pull requests of coordinated repositories count (`hub.core_repo.coordinated`, ADR-1516): a repository the hub reads only for the overview takes part in no coordination of A38, the guard of ADR-1517 neither, and the task links it kept from its time as a core repository (E-66) wake no session.
- Whether the hub read each such pull request since the turn end: its row was written since then (`hub.core_pull.read_at`), or a reconciliation of its repository that started since then completed (`hub.core_repo.reconciled_at`, without `read_error` and `read_failure`).
  The reader rewrites a pull request's row only when its state differs, so an unchanged draft keeps its older `read_at`; the completed reconciliation that listed it is what says it was read.
  A reconciliation is complete when every page of its open pull requests was answered and every pull request it queued because its state differed was written; the reader then writes `reconciled_at` with the reconciliation's start time (`agent_hub.pulls.reader`, hub migration `20261217214854_core_repo_reconciled`).
  `hub.core_repo.read_at` is no such proof: the reader writes it with the repository's facts after the first page, and a hold of the rate guard or a failed read can end the pass while the differing pull requests still wait in its queue.
  A pass ended by a hold or a failure leaves `reconciled_at` as it was.
  The column is a bump column of the row history like `read_at`, because every completed reconciliation moves it about once a minute without any other change.
  A reader that is not configured, failed or has not completed a reconciliation since the turn end leaves the pull request unread.

### 2. The decision

The job `supervision.sweep` decides every candidate task once a minute, each in a transaction of its own (`agent_hub.supervision.store.step`, the rule `agent_hub.supervision.rules.decide`):

- Nothing to supervise (`resolved`): the task is closed, the mode `coordinator` is on, a person stopped the session or interrupted its last turn, or no pull request of section 1 lacks a review.
- Amended by the ADR-1417 addendum "The hand-back": a task in the mode `coordinator` is decided as a task without the mode for the pull requests the mode handed back to it (`Pull.handed`).
  The mode runs its other pull requests, so they are left out of section 1 for it.
- Amended by the ADR-1417 addendum "The way back": a pull request the hub drives for another open task in the mode is left out of section 1 as well (`coordinator.store.driven_by_other`).
- Not now (`wait`): the session did not end its turn normally after the newest input of a person (it works, starts, failed, a person's prompt waits), the turn ended less than two minutes ago, an operation of the task runs, or the attention record is anything but `merge`, `done/idle` or `blocked/pulls_unfinished`.
  It also waits while the hub has not read a pull request since the turn ended (section 1) and the turn ended less than 17 minutes ago.
  The 17 minutes are the grace and three of the reader's longest reconciliation intervals (300 seconds); after them the stored state decides, so a reader that is not configured or keeps failing never holds a task silently for good.
  It waits in the same way while an unfinished head holds a stored conflict that is not current (section 1) and the turn ended less than 17 minutes ago.
  The same bound ends this wait, because the answer comes from the same reader: after a push to the base it reads every open pull request of that base again (`base_moved`), so a reader that works answers within the bound, and one that does not would hold the task for good.
  After the bound the stored conflict at that head decides as a current one does: the pull request is left to the rules of conflicts and never woken for, and a clean answer of GitHub makes it a case again.
  So a question, an approval, a refused operation, a credit or quota wait, an urgency hold, a GitHub or model wait and an untold conflict keep their own record and their own way on.
- A case: the hub wakes the session once for the set of unfinished pull requests and their heads (`woken`).
- It escalates the case once, as `blocked/pulls_unfinished`, when the session ended a turn normally after the wake and the set did not change (`no_progress`), when the wake was not reported delivered within 15 minutes and the session ended no turn after it (`undelivered`), or when two wakes were given under the same input of a person already (`limit`).
- `no_progress` is judged against the time of the wake, not the time of the delivery report: a report that failed (a transport error, a `503`) is repeated only after the session took the prompt and ended that turn, so the report's time says nothing about the turn.
- A new head is progress: it is a new case under the same input and gets the second wake.
- An escalation is cleared (`cleared`) once nothing is to supervise; a new input of a person lifts it at once, because the attention record counts it only under the input it was made under.
- A cleared escalation still counts for its set of heads and its input, wherever it stands in the task's rows (`rules._escalated`, as an ended wake counts in `rules._ends`).
  When the same heads come back unfinished under the same input, they are neither woken nor escalated again, so the attention record does not flip between `blocked/pulls_unfinished` and the record before it.
  A new head or a new input of a person is a new case.
- A wake is ended (`resolved`) once nothing is to supervise while it is the task's newest row: it is no longer listed to the device, and the task leaves the candidates of the sweep.
  The attention record never counted the wake, so it is not refreshed.
  An ended wake still counts for its set of heads and its input, but it decides nothing more: the same heads under the same input are neither woken again nor escalated; a new head or a new input of a person is decided anew.

Each decision appends one row to `hub.task_supervision` (append-only, E-66) and the audit row `task.supervision {event, reason, pulls}` by the hub.
Nothing repeats: one wake per set of heads and input, at most two wakes per input, one escalation per case.
The newest row of a task is always its newest row that is not `delivered` (`agent_hub.supervision.rules.newest`), for the decision, the candidates, the attention record and the list of wakes.
A device that listed a wake just before the sweep escalated it may report `delivered` after the escalation: that row is kept (E-66), but it never takes the place of the escalation, so the record stays `blocked/pulls_unfinished` and the case is not escalated a second time.

### 3. The wake

- The wake is a notice of the kind `supervision` of `GET /v1/device/notices` (ADR-1316 P4), listed for the task's newest main session on its device while that session has ended its turn, while the wake is the task's newest row (section 2), was not delivered and no input of a person came after it.
- The hub writes its text (`agent_hub.supervision.texts`): the pull requests with their heads and what is missing, the request to continue with the work the instructions authorize and to keep every limit of the instructions (for example draft only, no merge, no deployment), and the request to say in one sentence why when the instructions do not authorize it or something blocks it.
- The device hands the text unchanged as a platform prompt with the cause `branch` of the conflict watch's notice (the branch keeper's until ADR-1316 P9a) and reports `delivered` (audit `task.supervision` by the device); it decides nothing (E-76).
- A runner of version 4 drops a notice of an unknown kind, so the runner version and the hub's minimum become 5 (E-89).
  ADR-1517 (merged on develop) adds the notice kind `pull`, the switch `open_pull_guard` and runner version 4; this pull request needs 5.

### 4. The attention record

- Rule 6 of ADR-076 gets the reason `blocked/pulls_unfinished` (ref: the main session), after `conflict_untold` and before `merge`, for an idle task whose newest supervision row (section 2: never a `delivered` row) is an escalation under the newest input of a person.
- Its situation is "stuck": a person opens the task and writes to the agent; the notification of a new `blocked` occasion tells the owner (ADR-076 section 5).

### 5. The coordination with the guard of open pull requests (ADR-1517)

The owner decided on 2026-12-17 (option A), in the owner's words:

> implement option A in existing DFXswiss/agent PR #1490 against develop.
> Keep both mechanisms and switches.
> Ensure ADR-1517 skips a PR head already woken or escalated by pull_supervision, including concurrent checks.
> Preserve independent behavior when disabled and eligibility of new heads.

- Both mechanisms and both switches stay; neither wakes a session twice for one head of a pull request.
- The skip is per pull request and head, whatever the task.
  The guard orders for the pull request's responsible task (ADR-1137 §6: the open task of the newest `created` link first), and the supervision wakes the task that moved the head after a person's input; they differ when one task pushes to, rebases or resolves the conflicts of another task's pull request, as in the incident.
- The guard skips a head the supervision woke or escalated (ADR-1517 §5): while `pull_supervision` is on, a `woken` or `escalated` row of any task that names the pull request's row at exactly its current head leaves the pull request alone at that head, whatever row is that task's newest (`agent_hub.openpulls.store`, rule 5).
  Amended on 2026-12-28 (#3801): a refused row of the test runs the task was not told of is told all the same (ADR-1517 section 9), because the supervision names no row.
  From that order on the guard leads the head, because the supervision takes no case for a head the guard ordered for (#3852).
  The supervision names a pull request only for a task with a link that moved its head, and the hub deletes no link (E-66), so rule 5 reads the rows of the tasks of those links (index `core_pull_task_pull`, then `task_supervision_task`); no index over `heads` and no migration are needed.
- The converse holds as well, because the supervision may wake after the guard: it waits for the reader, for an operation or for a quiet attention record, while the guard waits ten minutes after the turn end.
  While `open_pull_guard` is on, a head for which the guard ordered a `notice` or a `start` for any task (`hub.core_pull_order`) is the guard's, and the supervision takes no case for it (`Pull.guarded` in `agent_hub.supervision.facts` and `rules.case`).
  The supervision reads those orders by the index `core_pull_order_head` of `hub.core_pull_order` (`core_pull_order_once` until the amendment of ADR-1517 of 2026-12-19).
- Both skips are per head: a new head is decided again by either, unless the other one already woke, escalated or ordered for that head.
- With one switch off the other mechanism reads none of its rows and acts as it did alone, whatever rows exist; with both off nothing acts.
- With one switch off neither mechanism takes the lock of a pull request (`PULL_LOCK`, below).
- Nothing new is written for a skip: the guard's step is `left` with the reason `supervision`, and the supervision's case leaves the head out.

**Locks.**
- Both decide a task only under the task's row and take it without waiting: the supervision `FOR NO KEY UPDATE SKIP LOCKED` (`agent_hub.supervision.store.step`), the guard after its tried prompt lock with `watch._task_free` (`FOR NO KEY UPDATE SKIP LOCKED`), both then `lock_task` on the row they hold.
  Both take the row lock of every writer of a task (`agent_hub.sessions.taskstate.ROW_LOCK`), never `FOR UPDATE`.
- The task row no longer covers both sides, because the two may decide different tasks for one pull request.
  So, while both switches are on, each also takes the lock of the pull request before it reads the other's rows, tried and never waited for.
  It is a transaction-level advisory lock keyed by the pull request's row: `pg_try_advisory_xact_lock(PULL_LOCK, hashtext(core_pull.id))`, `PULL_LOCK` 742181490 in `agent_hub.supervision.facts`.
  The guard takes it for the pull request it decides (`openpulls.store.step`, else the step is `busy`); the supervision takes it for every open pull request whose head the task ever moved, in the order of their rows (`facts.lock_pulls`, a superset of what `facts.read` can name; else the task is decided on the next pass).
- Each writes its wake or order in the transaction that holds the lock, so of two decisions of one pull request at once, for the same task or for two, one skips and decides on its next pass after the other committed, and then reads the other's row.
- The order of the locks: the guard takes the prompt lock (tried), the task row (skipped when held), the pull request's lock (tried), then, when it writes, the global audit lock (`agent_hub.audit.chain.AUDIT_LOCK`).
  Its start of a closed task reopens it, whose trigger of `20261214231556_core_pull_claimed` then takes the task's state lock and the claim locks `core_pull_claimed:<repo_id>` of the task's repositories.
  The supervision takes the task row (skipped when held), the pull requests' locks (tried), then the audit lock.
- No cycle can form: a wait cycle needs every member to wait, and the prompt lock, the task row and the pull request's lock are only ever tried or skipped by these two sweeps (no other code takes `PULL_LOCK`), so neither sweep ever waits for one of them and holding one adds no edge to a wait-for graph.
  The only locks either sweep waits for are the audit lock and, behind it, the state and claim locks the reopen trigger takes in the order every writer takes them (audit lock, task state, claims in the order of their keys).
  A writer that holds the audit lock and then locks a task row (the device's conflict report, `watch._task_free`) takes that row without waiting too.

## Consequences

- The session of the incident would have been woken at about 16:24:14 with both drafts and their missing reviews named, and the task would have been shown as stuck instead of "waiting for the merge" had the wake not helped.
- An instruction that asks only for part of the work (for example "only fix the conflicts") costs one wake, which the session answers with one sentence; the task is then shown to a person.
- Not covered: pull requests outside the core repositories the hub keeps (ADR-1137), checks (only the reviews of the head are read), work that is not a pull request, and subagent sessions (their main session is supervised).
- Data change: the table `hub.task_supervision` (migration `20261217164326_task_supervision`); contract changes in `contracts/changes/PULL-SUPERVISION.md`.
- Roll-out: runners first, then the hub (runner version 5, [platform-release.md §1.2](../runbooks/platform-release.md#12-a-release-that-raises-the-runner-version)); the switch is on only where `src/agent_hub/features.json` says so.

## Alternatives

- **Read the session's last answer** (as ADR-497 does for a moved target branch): the hub does not read answers, and a text pattern misses every wording it does not know.
- **Wake every task with an open draft**: an open draft is no instruction; a person may have stopped the work on purpose.
- **Let the client poll and remind**: the client is not always open, and the hub decides coordination (E-88).
- **Switch the coordinator mode on for every task**: the mode is opt-in by the owner's decision of 2026-12-16 (ADR-1417).
