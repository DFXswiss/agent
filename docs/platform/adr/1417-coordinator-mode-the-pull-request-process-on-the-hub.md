# ADR-1417: Working mode `coordinator` - the hub runs the pull-request process of a task as a static state machine

Status: Proposed (2026-12-16); supersedes [ADR-840](840-coordinator-mode-first-slice.md); amends [ADR-098](098-working-modes.md) §5 (the row `coordinator`).
Amended by [ADR-1469](1469-coordinator-the-hub-prepares-the-base-merge.md) (2026-12-17): with the switch `coordinator_base_merge` the job `conflict` names the files both sides changed and the steps that avoid the known refusals.
Amended on 2026-12-21 by the owner's decision on D-1 of [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (section 6): the hub makes the process writes itself - the review comments, the label `ci` and the closing comment here, Ready with #1939.
Amended 2026-12-21 (addendum "fewer GitHub reads and no turn that only holds a job back"): a brief `github.get_pull_request` of a core pull request comes from the hub's state, and the hub sends the turn rules of this mode, so neither the turn-end guard of ADR-497 nor a quiet wake starts a turn that only waits for the next job.
Amended by the addendum of 2026-12-21 ("No silent stall"): an unconfirmed job no longer holds the machine, and the hub starts a main session for a job no session can take.
Amended by the addendum of 2026-12-21 ("Every silent wait names its reason"): a step that waits without a job records and audits why.
Amended 2026-12-21 (section "Addendum 2026-12-21: the model of Review 2 and every verdict"): the job `review_2` names its model, only a Review 2 of that model counts, and `github.list_reviews` lists the task's verdicts of every device.
Amended by the addendum of 2026-12-21 ("Every open pull request"): the driver keeps every open pull request of the task, not only the newest.
Amended by the addendum of 2026-12-22 ("No job for a head without change"): a head that adds nothing to its base gets no review or check job; `observe` names `no_change_yet`.
Amended by the addendum of 2026-12-24 ("An early stop no job continues"): a task the machine drives no open pull request with a change for has the turn rules of a task without the mode, and an early stop of a draft with changes is continued.
Since 2026-12-31 only a job handed over after the reported turn ended, or a session no person ever instructed, leaves an early stop to the mode's jobs.
Amended by [ADR-3486](3486-every-pull-request-of-a-task-is-driven-in-parallel.md) (2026-12-27): while the hub leads, Review 1 of a finished head is the first job, and the jobs of a task's pull requests are given in parallel; the bound of one job at a time holds per pull request.
Amended by the addendum of 2026-12-27 ("A session leaves the mode on"): a session never switches the mode off while its task has an open pull request.
Amended on 2026-12-27 by [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md): Review 2 waits for the light checks of the head, and missing rows of the heavy runs give the job `fix_checks` only after a Review 1 without a defect.
Amended on 2026-12-28 by the same decision: light checks that are queued or run are never `checks_held`, rows nobody has judged yet are waited for, and `fix_checks` stays the job of its head while the checks are pending again.
Amended on 2026-12-28 by [ADR-3374](3374-a-new-ignore-of-a-test-row-names-its-repair-task.md) point 6: `fix_checks` names the rows of the test runs the hub refuses, and a row refused only after that job gives a new one for the same head, which counts a round.
Amended on 2026-12-30 by [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md) point 9: a job `fix_checks` for the rows of the heavy runs that no session got yet is withdrawn, and none is offered again, while the head does not wait for these rows alone.
Amended on 2026-12-30 by the same point: stale facts of the head only hide such a job from the device, with their read reason as the reason of the wait, and after `CHECKS_WAIT` the hub asks as after a wait for the checks.
Amended on 2026-12-27 by [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md): a head the hub carried a review record over to gets no review job of that run, also after a conflict in nothing but Markdown and CSV files or a commit of only CSV files ([ADR-3588](3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md)).
Amended on 2026-12-27 by [ADR-3364](3364-a-job-nobody-works-on-is-ordered-again.md): while the hub leads, a conflict, fix or `ask` job nobody works on is ordered again without an end, so `asked` is no last step.
Amended on 2026-12-27 by [ADR-3370](3370-a-job-no-session-takes-starts-a-session.md): an unconfirmed job is told again at growing intervals, a resting session that never takes it is replaced after one hour, and a start that ended without taking it is repeated.
Amended on 2026-12-27 by [ADR-3371](3371-a-finished-pull-request-names-what-holds-it.md): the step `done` reads what holds the finished pull request, orders a job for what a session can remove, names a person's step `person_merge` and gives the hub one hour for its own.
Amended on 2026-12-27 by [ADR-3398](3398-the-hub-leads-every-open-pull-request-of-a-task.md): while the hub leads, a hand-back ends once the hub can lead the pull request and is ordered again until then, and the wait for a person holds only Ready and the merge.
Amended by the addendum of 2026-12-28 ("Whether the hub leads is a setting of the workgroup"): whether the hub leads is a setting of each workgroup, off by default, in place of the switch `hub_leads_pulls`.
Amended by the addendum of 2026-12-31 ("The way back"): the setting switched off ends the modes the hub switched on itself, a session learns that it leads its pull request itself again, and a new responsible task goes on from the state kept for the head.
Amended on 2026-12-31 by [ADR-4718](4718-every-round-of-a-pull-request-counts.md): while the hub leads, a head after a review with defects counts a round in a total that survives the job `ask`, and from ten rounds in all on Review 1 waits longer each time.
Amended by the addendum of 2026-12-31 ("One failing pull request stops no other"): each pull request of a task is decided in a savepoint of its own, and a decision that keeps failing is shown and audited.
Amended by the addendum of 2026-12-31 ("The figures of named tasks"): one read-only command shows how the pull requests of named tasks went, with the mode or without it.

- [KONZEPT](../KONZEPT.md): [E-88](../KONZEPT.md#e-88), [E-76](../KONZEPT.md#e-76), [E-32](../KONZEPT.md#e-32), [E-60](../KONZEPT.md#e-60), [E-66](../KONZEPT.md#e-66), [E-87](../KONZEPT.md#e-87), [A2](../KONZEPT.md#a-2), [E-89](../KONZEPT.md#e-89), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: A person switches the working mode `coordinator` on for a pull-request task.
  From then on the hub, not the model, decides every step of the task's pull request: it reads the head, the conflict state, both review runs and the checks from its own pull request state (ADR-1137), decides the next step with a fixed state machine and gives the task's session one bounded job per pull request at a time.
  The model only writes code, fixes findings and red checks, resolves conflicts and carries out the GitHub writes the hub names.
  Version 1 moves today's process 1:1 from the model to the hub: same steps, same order, same review, CI and Ready rules.
  The one addition is the closing comment of a finished head, which the owner ordered for this mode (section "Owner decisions of 2026-12-16").

(Numbered after its pull request, `adr/README.md`.)

## Owner decisions of 2026-12-16

David May, an owner of this repository, decided on 2026-12-16 (quoted from the task's order):

- "bau mal opt-in, dann können wir testen und später alles switchen": the mode is opt-in (ADR-098 §2, nothing switches it on by itself); making it the default of every pull-request task is a later, separate owner decision and not part of this ADR.
- "alles, was statisch geht soll statisch sein": every step that needs no model is decided and sequenced by the hub.
- "Zuerst auf statisch umbauen und dann optimieren.": version 1 ports today's process without redesigning it; optimizations come later in separate tasks (section "Later").
- The reduction of the session brief for tasks in this mode comes in a follow-up pull request, not in this one.
- The hub's static work includes the closing comment, in the words of the task's order: "write the closing comment from a template filled from the verdicts and check results".
  Today's process has no such comment, so it is the one deliberate addition of version 1; everything else is ported unchanged.

## Context

- [ADR-840](840-coordinator-mode-first-slice.md) designed the first slice of this mode as a driver on the runner device; its pull requests (#842, #1120) were closed unmerged on 2026-12-14.
  The reason: the driver decided on the device (poll intervals, wait limits, review retries, round limit), which rule E-76 ([ADR-820](820-a-device-decides-nothing.md)) forbids, and #886 already wakes a waiting main session.
- Rule E-88 ([ADR-1316](1316-hub-work-runs-only-on-the-hub.md), 2026-12-15) moves all coordination to the hub: the hub decides and carries out coordination itself.
  That removes the reason for the closing, provided the state machine lives entirely on the hub.
- The hub already holds every fact the process needs, for every pull request its reader keeps ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)).
  These are the head, the draft state, the labels and GitHub's conflict state (`hub.core_pull`), the A38 review comments per run and head (`hub.core_review`), the checks of the head (`hub.core_pull.ci`) and the task links (`hub.core_pull_task`).
- The hub already tells a session of work without the device deciding anything: the notices of ADR-1316 P4 (`GET /v1/device/notices`), where the hub writes the text and the device only hands it to its session.
- `hub.task_mode` already keeps a driver state per task and mode, with its history (ADR-098 §3, E-66), and the audit action `task.mode_driver {mode, step}`.
- The legacy coordinator (`docs/issue-coordinator.md`, `src/agent_cli/coordinator*.py`) is the reference for the order of the steps: implementation, review pair 1 and its comment, review pair 2 and its comment, CI, Ready.

## Decision

### 1. An opt-in working mode

- Catalogue entry `coordinator`, version 1, `test: false`, no driver (`drivers: []`, the hub decides, as for `auto_merge` and `monitor`), settings the empty closed object, needs none, accesses none, `passes_on: false`.
- `operations` lists the types the jobs of section 5 ask of the session.
- Brief: the section "Working mode: coordinator" of `images/harness/RULES.md`.
  Since #3125 its rules are the section "Working modes" of `RULES.md` and the topic `mode-coordinator` ([ADR-2944](2944-session-rules-are-a-core-with-a-reference-on-demand.md)).
- A person switches it on in the web (task page, "Arbeitsweisen"), with the agent tool (`agent-platform task mode on --task <task> --mode coordinator`) or with a sentence of the instruction (`task.mode` with the quote, ADR-098 §3).
- Without the mode a task works exactly as today; nothing of this ADR runs for it.
- `off` stops the machine at once and keeps its state; a later `on` clears the state (`agent_hub.modes.store.switch_on`), so the machine starts over.
  Amended on 2026-12-31: after an `off` of the hub's own the machine goes on from the kept state (addendum "The way back").

### 2. Where it runs: only on the hub

- The job `coordinator.sweep` of the hub (`agent_hub.coordinator.jobs`) decides the tasks with the mode on, at most 500 in a pass, 60 seconds after its last pass ended, each task in a transaction of its own, so no request waits behind it longer than one decision (ADR-1191 section 3).
  With more than 500 tasks each pass goes on after the last task of the one before, and a new process starts at the first one.
  Amended on 2026-12-27 ([ADR-3487](3487-a-finished-pull-request-is-decided-at-once.md)): the tasks of a pull request that changed are decided right after the hub built its facts, without waiting for that minute.
- It reads only the hub's own tables (section "Context"); it calls no device and reads nothing on GitHub itself.
- It keeps its state in `hub.task_mode.driver_state` of the task's mode row: the step, the pull request, the head, the round counter, the tries of a review run, the time the step began, whether the head got its closing comment, and the current job.
  The hub deletes nothing (E-66): the history of the row keeps every earlier state.
- A new step is audited `task.mode_driver {mode, step}` by the hub.
  In `start` the state also names why the hub keeps no pull request of the task (`start_reason`, `start_code`, `start_read`), and each new reason or code is audited once as `task.mode_driver {mode, step, reason, read_code?, read_status?, read_at?, read_remaining?, read_reset_at?}` (second live test of the mode, 2026-12-21).
  With `read_failed` and `read_throttled` the failed read is GitHub's error and the account's quota from the hub's own records, with the names of auto-merge's audit and never GitHub's message; a changed time or count of the same failed read is kept on the state and writes no audit row.
- The state stays at the hub: a mode without a device driver (`drivers: []`, `agent_hub.modes.catalog.driven`) gets no driver state in the device state (`driver` null) and takes no driver report of a device (`404`), so no device reads or overwrites what the hub decided.
- A task whose decision fails is logged with its ID and left; the pass goes on with the other tasks.
- The device decides nothing (E-76) and coordinates nothing (E-88): it fetches the job like every other notice and hands the hub's text unchanged to the session (section 5).
- The task's pull request is the highest number among the pull requests it opened (link role `created`) or names in its title, among those the hub's reader keeps.
  Amended by the addendum of 2026-12-21 ("Every open pull request"): every other open pull request of the task is driven as well, each with its own state.

### 3. The state machine

The machine is a pure function of the facts and the stored state (`agent_hub.coordinator.machine.decide`).
It decides only while the task's newest main session has ended its turn (`idle`, `suspended`) and its current job was delivered, so a session that pushes in steps is never reviewed in the middle of its work.
While the hub leads, the turn counts only while it is on that pull request, and it has finished the head also in the cases of point 2 of [ADR-3486](3486-every-pull-request-of-a-task-is-driven-in-parallel.md).
Amended by the addendum of 2026-12-21 ("No silent stall"): after `DELIVERY_BOUND` the job's review result counts as its delivery, and a main session that ended at least `GUARD_AFTER` ago, or none, counts as one whose turn ended.
The steps, in the order of today's process:

- Step: `start`
  - The hub: waits until the task has a pull request the hub keeps.
  - The hub records why it has none with auto-merge's reasons of a link without facts (`agent_hub.automerge.reads.reason_of`): `not_tied`, `not_core`, `read_failed` with its code (for example `not_configured`), `read_throttled` or `not_read_yet`.
- Step: `observe`
  - The hub: a new head starts here; the next of the steps below that applies decides.
- Step: `conflict`
  - The hub: GitHub reports a conflict for the head (`mergeable` current for that head; a moved base alone is none).
    It gives the job `conflict` and counts a round - unless auto-fix (ADR-1088) is in effect for the pull request, which orders the same fix; then it only waits.
- Step: `review_1`, `review_2`
  - The hub: no valid Review 1 (then Review 2) comment names the head.
    It gives the job `review_1` / `review_2`.
    Amended by the addendum of 2026-12-23: no review job while GitHub's merge state of the head is not current (`merge_unknown`, bounded by `MERGE_WAIT`).
    Amended by the addendum "A review needs no fresh read": only a last answer that was a conflict still holds the review.
    As today, a review run posts its A38 comment only without a defect: its findings go to the session in the job, which fixes them and pushes a new head, whose review the hub orders again.
    No result within `REVIEW_WAIT`, or an invalid record posted after the job, gives the job once more; the second time it asks the person (`no_verdict`).
- Step: `fixing`
  - The hub: a review comment of the head reports defects (job `fix_review`; a Review 2 record or one a person posted), or a check of the head failed (job `fix_checks`); each counts a round.
    While the checks of the head are pending again, that job stays, so the same red check gives no second one and no second round.
    No new head within `FIX_WAIT` after the job asks the person (`no_push`).
    Amended by [ADR-2911](2911-sessions-ask-nothing-open-steps-for-a-person.md) decision 9: the job `ask` asks nobody, and `no_push` waits while work on the pull request goes on.
- Step: `checks`
  - The hub: both reviews of the head are clean - since ADR-3478 Review 1 alone - and its checks are pending or not started; after `CHECKS_WAIT` it asks the person (`checks`).
    While the hub leads, that question ends once the checks of the head ended, also with rows of its heavy runs still open.
    Amended on 2026-12-31 (#4696): while the hub leads, `CHECKS_WAIT` counts once per head, and the job comes after 15 minutes where nothing makes the checks green by itself (addendum "The hub leads every pull request").
    For missing light checks those 15 minutes count from the later of the begin of that wait and the hub's newest start of them, so the job can come later than 15 minutes after the wait began (`machine._checks_end`).
    The checks of the head are those auto-merge judges (`hub.core_pull_facts`, ADR-1316 P5), taken only while auto-merge itself may decide on them (`hubfacts.fresh`).
    `fix_checks` comes only for a red check of the head (`red_checks`, the A38 verdicts left out), `closing` only when every check ran and passed (`checks`) and the light checks of the trusted lifecycle have a run (`light_missing` false); everything else waits.
    The raw rollup `hub.core_pull.ci`, which counts the cancellers' skipped runs, never decides.
    Auto-merge's build of these facts also takes the pull request of a task with the mode (`hubfacts._COORDINATED`), whatever auto-merge's setting of a link says and also for a pull request linked only by its title; the facts merge nothing by themselves.
- Step: `closing`, `done`
  - The hub: both reviews are clean and the checks of the head passed: the job `closing` once per head, then `done`.
    Amended by [ADR-3371](3371-a-finished-pull-request-names-what-holds-it.md) (point 7): while the hub leads and its closing record alone counts, `done` comes at once, and the job only for a draft whose Ready is left to its session.
    From there the existing auto-merge of the hub takes over where it applies (ADR-695, ADR-1276); a person merges everything else.
- Step: `asked`
  - The hub: the job `ask` once; the machine then waits for a new head (which starts the rounds from zero) or for the person to switch the mode off and on.
    Amended by [ADR-3364](3364-a-job-nobody-works-on-is-ordered-again.md): while the hub leads, the job comes again when nobody works on it.
- Step: `closed`
  - The hub: the pull request is merged or closed; reopened, the machine starts over.

A round that would exceed `ROUNDS` asks the person (`rounds`) instead of waking the session.
Amended by [ADR-4718](4718-every-round-of-a-pull-request-counts.md): while the hub leads, the total of the rounds goes on after that job.
Every new head goes through both review runs again, as today; the reduced review of a merge-only or Markdown-only head (ADR-1193) is part of the job `review_1`, as it is part of the session's work today.
With the switch `coordinator_review_carry` on, a run the hub carried over to the head - its own diff proved unchanged against the head of a clean review - needs no review job ([ADR-1468](1468-carry-over-of-reviews-in-the-coordinator-mode.md)).
While the review records decide, only the record of [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md) carries a review (ADR-1468, amended on 2026-12-31).
With the switch `coordinator_review1_scope` on, Review 1 of a later head reviews the interdiff the hub names; Review 2 stays a full review ([ADR-1476](1476-scoped-review-1-of-a-later-round-in-the-coordinator-mode.md)).
While the review records decide, [ADR-3099](3099-the-review-of-a-conflict-resolution-reads-only-the-resolution.md) stands in place of ADR-1193 and ADR-1476 here: a head that only merged its base gets both runs as a reduced review of the resolution, every other later head without a carried-over run gets the full review of both, and no job names an interdiff.

### 4. The constants of version 1

`ROUNDS` 10, `REVIEW_TRIES` 2, `REVIEW_WAIT` 4 hours, `FIX_WAIT` 2 hours, `CHECKS_WAIT` 6 hours, one pass a minute.
They are the hub's decisions, constants of version 1, the values of ADR-840; they become settings with the first mode version that has settings (ADR-098 §4).
A wait counts from the delivery of the job that started its step, since a job waits for a session whose turn has ended.

### 5. The jobs and how they reach the session

The hub writes every job (`agent_hub.coordinator.texts`): a head line that names the pull request, the head and the job, its steps, and the line "Do only this job, then end your turn: the hub decides the next step."
A job reaches the session as a notice of the kind `coordinator` of `GET /v1/device/notices` (ADR-1316 P4), only while the task's newest main session runs on the requesting device and has ended its turn (while the hub leads also in a running turn, [ADR-3486](3486-every-pull-request-of-a-task-is-driven-in-parallel.md)); the device reports `delivered` and the hub marks the job delivered.
The device reports `delivered` again with its next fetches until the hub took it, also while the session works and the hub no longer lists the job; about an hour after the listing ended it stops, and the next listing settles it.
A job the hub lists although its session accepted the prompt before - the report was lost, also by a restart of the runner - is reported `delivered` and not handed again.
The runner hands the kind as a mode's prompt (cause `mode`); a runner of version 2 drops it, so this change raises the runner version to 3 (E-89).

- Job: `review_1`, `review_2`
  - The session: requests `subagent.request` with an explicit `model_id` and the hub's fixed review prompt for exactly this head (read CONTRIBUTING.md and REVIEW.md at the base, review, post the A38 review comment of the run with `github.comment` and `a38_review`, give `review.verdict`, change nothing).
    Before Review 2: on a draft without the label `ci` it sets the labels the hub names (ADR-902), and in a private repository it runs the full suite and posts the local CI report (ADR-655).
    Amended by [ADR-4487](4487-review-1-runs-the-implementers-agent-program.md) (2026-12-30): the job of Review 1 names no `model_id`, so the hub starts it on the implementer's agent program.
    Amended by the addendum of 2026-12-23: the subagent of Review 1 runs under the profile `review`, answers with its comment, and the session posts that text unchanged, as for a Review 2 the central policy governs (ADR-1882).
- Job: `fix_review`
  - The session: reads the named review comment, fixes every finding on the same branch, runs the targeted tests, commits and pushes.
- Job: `fix_checks`
  - The session: reads the failed jobs (`github.get_job_logs`), fixes them, commits and pushes; a failure the change did not cause is re-run (`github.rerun`) where the repository permits it.
    DFXswiss/agent leaves retries to a person under its default CI budget (ADR-1467 section 2).
- Job: `conflict`
  - The session: `github.merge_base`, resolves the conflicts, commits with `merge: true` and pushes to the same branch; for a fork head it uses `github.rebase` of its own fork branch.
    Changed by [ADR-1088](1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md) (amendment of 2026-12-27): it merges itself at once, pushes before any test and runs the targeted tests after the push.
- Job: `closing`
  - The session: posts the closing comment the hub wrote, filled from the review comments and the checks of the head (the owner's addition above).
    Ready follows the repository's own rules, as today: where the trusted `.github/pr-guard.json` gives Ready to its guard (`lifecycle.auto_ready`, as in DFXswiss/agent), the session requests nothing; elsewhere it requests `github.update_pull_request` with `draft: false`, which the platform grants only under ADR-1298.
    Changed by [ADR-1905](1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md) (2026-12-21): the session requests `draft: false` in every repository, also where `lifecycle.auto_ready` is set (`coordinator.texts.READY`).
- Job: `ask`
  - The session: asks the person with `human.question` in the hub's words.
    Changed by [ADR-2194](2194-sessions-work-their-task-through-to-the-end.md) (2026-12-23): the question names the reason `order_conflict` (the working mode the person chose cannot finish the pull request); the other job texts tell the session to decide an open point itself and to ask only for one
    of the four reasons of the harness rules, and a manual retry of a red check is asked with the reason `reserved_approval` (`coordinator.texts`).
    Changed by [ADR-2911](2911-sessions-ask-nothing-open-steps-for-a-person.md) (2026-12-26): the job asks nobody; the session repairs the cause itself, takes another way when the same cause comes a second time ([ADR-3364](3364-a-job-nobody-works-on-is-ordered-again.md)), and reports in one plain sentence what a protection makes impossible for it (amended 2026-12-27, #3282).

The session does not decide the next step; it ends its turn after each job.

### 6. The writes the hub makes itself, and the other gaps

- **GitHub writes (decision D-1 of ADR-1316: decided by the owner on 2026-12-18 for merges, ADR-1660, and extended on 2026-12-21 to the process writes).**
  Until 2026-12-21 the hub held no write credential for these writes, so every GitHub write of the process was an operation of the task's session (or of its review subagent) carried out on the hub's job; in the second live test of the mode (2026-12-21, on #1880) the review subagents' profile was refused `github.comment` every time and the main session posted every review comment by hand.
  Owner decision of 2026-12-21, in the owner's words: "D-1 of ADR-1316 is extended from merges to these process writes: review comments, label `ci`, closing comment, Ready."
  (David May, 21.12.2026).
  - **Credential.**
    The hub makes them with DFX Agent's App on the merge executor's credential path (ADR-1660 section 7): the hub's shared credential provider of that App, here its role `coordinator` and operation `pull.comment` (`pull_requests` write, `metadata` read, a comment or an added label) for exactly the pull request's repository.
    The merge executor itself sends only the merge and, before it, the merge of the base into the checked head ([E-93](../KONZEPT.md#e-93) point 7, [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 4); these writes are the work of the hub's coordination executor, the job `coordinator.writes` (`agent_hub.coordinator.writes`).
    Like the merge writer it writes only for the task's organization and only in its scope ([ADR-1778](1778-github-access-is-the-organizations-decision.md)), the scope the merge executor reads and refreshes, so it reads nothing at GitHub itself ([E-93](../KONZEPT.md#e-93)).
    Outside that scope a write is refused `not_found`; while it is not known, the hub makes none of these writes and the jobs stay as section 5 describes them.
  - **What it writes.**
    Only what a job of the state machine produced (`machine.State.writes`), only on the pull request of a task with the mode, each write at most once; never code, never a push, never a deletion.
    While the executor can write for the task's organization (`writes.writes_for`: the provider is ready and acts for it), the `review_2` job no longer names the label step and the hub sets `ci` on the draft itself; the `closing` job no longer carries the comment and the hub posts the closing comment itself, from the same template.
    Without it the jobs stay as section 5 describes them.
    A label or closing comment the hub could not write - the executor became unavailable (`refused:hub_writer_unavailable`), GitHub refused, or the answer did not come - is never left open: the machine gives it back to the session once, as the job `write_back` with the same step the session would have had.
    A closing comment whose answer did not come (`unclear`) may be on GitHub already and is never given back, so it is never posted twice; an added label is the same however often it is added.
    In a fixing, conflict, re-run or ask step the give-back waits until the step ends, because that step's job is never replaced; a fix's new head drops the write and records its own.
    The hub audits the job `write_back` like every new job (`task.mode_driver {job, head}`; the audit's `job` takes `write_back`, `contracts/changes/ADR-1417.md`).
    A claimed write whose outcome was never recorded (the hub stopped after the call) is ended `unclear:no_outcome` after ten minutes and handled like every unclear write.
    A scoped Review 1 ([ADR-1476](1476-scoped-review-1-of-a-later-round-in-the-coordinator-mode.md)) names its scope in its record, so the session posts it as before.
  - **Ready** comes with the open pull request #1939 (WP-29b): there the hub decides and writes the session's `github.update_pull_request` with `draft: false` and auto-merge's Ready of a finished draft.
    Until it is merged, the closing job keeps the session's Ready step of section 5.
    Amended on 2026-12-31: #1939 is merged since 2026-12-23 ([ADR-1939](1939-the-hub-decides-and-writes-ready.md)), and since #4711, while the hub leads and its closing record alone counts, the closing job comes only where Ready is left to its session ([ADR-3371](3371-a-finished-pull-request-names-what-holds-it.md) point 7).
  - **Review comments.**
    The reviewer's text and verdict are sealed for the hub (`agent_hub.operations.reviews`) and the hub keeps no text ([E-67](../KONZEPT.md#e-67));
    so the review comment the hub posts is the A38 record of a run without any defect, built from facts.
    These are the run, the head, the passes, the model the hub recorded for the reviewer's session with its label in the hub's model catalog and the provider of its family ([E-80](../KONZEPT.md#e-80)), the run's fixed prompt and the auto-merge class the reviewer confirmed, with nothing set aside (`texts.review_record`);
    the hub's copy of the guard's parser must read it as a clean review of exactly that run and head before it is posted.
    The hub records it when the hub-started review run (the parallel task T2) reports such a pass (`writes.record_review`), only for the task's current review job of exactly that head, for a subagent of the task with that model, and only on a pull request DFX Agent's App opened - the A38 guard counts only the author's review comments.
    A Review 2 is recorded only when it ran with the model the central policy names for the base ([ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md)); the guard counts no other.
    A run with findings goes back to the session as before; a run that sets something aside, or a pull request of another author, keeps the session's posting of section 5.
    A recorded review comment the hub could not post goes back to the session once as the job `write_back`, with the record rebuilt from the write's facts, so the run never waits for it; one whose answer did not come (`unclear`) is never given back, as for the closing comment.
  - **Merge base.**
    `merge_base` and the resolution of a conflict stay with the session, because they write code.
- **Review runs.**
  The hub cannot create a subagent session outside the operation pipeline today, so the session starts each review run on the hub's job; that costs one short turn per run.
- **Pull requests the hub does not keep.**
  The machine works on the pull requests of `hub.core_pull`; for another repository it stays in `start`.
- **An ended main session.**
  A job waits until the task has a live main session again (a person's next instruction starts one); the hub does not start a session for it.
  Superseded by the addendum of 2026-12-21 ("No silent stall"): the hub starts one main session per job, and since [ADR-3370](3370-a-job-no-session-takes-starts-a-session.md) a further one when that one did not take it.

### 7. What stays as it is

- The review rule, the CI rule (ADR-902, ADR-655), the Ready rule (ADR-1298), the merge rules and auto-merge (ADR-695, ADR-1276) are unchanged; the mode only moves who sequences them.
- No new rule, refusal or gate.
- The session brief is unchanged in version 1; a follow-up pull request gives the tasks in this mode a short brief instead of the pull-request sections of `images/harness/RULES.md`.

## Addendum 2026-12-17: the triage of red checks (ADR-1467)

- Behind the switch `coordinator_check_triage` (`src/agent_hub/features.json`), the step `checks` of section 3 reads `red_checks` and `checks` without the failures of an older head on the head (the CI gate's "the branch moved after the gate's check"), from the fact `triage` of auto-merge's build ([ADR-1467](1467-coordinator-triage-of-red-checks.md) §1).
- A red head whose red runs the hub may re-run gets the job `rerun` once before `fix_checks` (ADR-1467 §2 and §3); the job counts no round.
  While the hub's own writer re-runs red checks (ADR-1661, addendum of #3056), no job is ordered and the step waits for that re-run in its place.
- The owner's decision of 2026-12-17 and the measurement are in ADR-1467.

## Addendum 2026-12-17: light checks on push (ADR-1478)

- Amended on 2026-12-24 ([ADR-1478](1478-coordinator-light-checks-on-push.md), amendment of that day): the light checks of a task in the mode start only after a Review 1 without a defect.
  The points below, and every later addendum that names light checks in a `review_1` job, hold only while the switch `coordinator_light_on_push` is on.
- Behind the switch `coordinator_light_on_push`, the first job `review_1` of a head names the dispatch of its light checks with `github.workflow_dispatch` ([ADR-1478](1478-coordinator-light-checks-on-push.md) §1).
  Since 2026-12-28 it names it as its last step, only once Review 1 of the head reported no defect, as the order of [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md) says; before, they ran in parallel with Review 1.
- A red check of such a head before Review 2 ends the wait for the reviews: `rerun` (ADR-1467) or `fix_checks`, which tells the session to end a Review 1 still running (ADR-1478 §2).
- The mode's operations gain `github.workflow_dispatch` and `subagent.stop`.

## Addendum 2026-12-21: the model of Review 2 and every verdict (second live test)

The second live test of the mode (2026-12-21, #1880) found three defects of Review 2 and of the verdicts; none adds a rule.

- The job `review_2` named no model: its order lacked the base branch by which the job's text finds the model of the approval policy (`texts.review2_model`, ADR-1882).
  Every `review_2` job of a head now carries the base, so it names the model and the profile `review` wherever the policy governs Review 2 of the base.
  `github.get_pull_request` names `review2_model` there already (`agent_runner.github.pulls.review2_of`); the live test's session ran on a runner from before it.
- An Opus Review 2 moved the machine on, although develop's policy requires `claude-fable-5-2`: `hub.core_review` kept no model, so every Review 2 of the head counted.
  The reader now keeps the model number every pass lane of a valid Review 2 names alike (`hub.core_review.model`, migration `20261221172108_core_review_model`).
  Step `review_2` of section 3 counts the newest Review 2 of the head only when it is of the model the policy requires for the base or invalid, and no older one stands in for it, as the guard and auto-merge choose it (`store.reviews_of`, `automerge.rules.review`).
  A valid Review 2 of another model is no Review 2 of the head, as ADR-1153 decision 3 counts it, so the machine orders Review 2 again with the model its job names.
  A row written before the column has no model until the reader reads its pull request again (`hub.core_review.model_read` false); until then its model is unknown, and the machine and the supervision hold their decision on the head instead of acting on data not read yet (`store.review2_unread`).
  A reconciliation reads every open pull request whose head has such a row once more, also when GitHub reports it unchanged (`hub.core_review.model_read`, `pulls.reader._differs`), so the old rows and the pull requests' stored runs follow the new counting.
  The row of a pull request keeps the policy's model its runs were counted under (`hub.core_pull.review2_model`); when a release changes that model for a base, a reconciliation reads each open pull request with a Review 2 comment once more, so `review2_result` and `merge_ready` follow the policy.
  The hub's supervision of unfinished pull-request work (ADR-1490) counts a Review 2 the same way (`supervision.facts.review2_of`), so a head with only a Review 2 of another model stays unfinished there too.
  The reader's runs of a core pull request count it the same way (`pulls.store.counted_review`), so `review2_result`, `merge_ready` and the overview no longer show such a head as ready to merge.
- `github.list_reviews` showed no verdict of head `bf04fbf`, although two were recorded: it read only the `review.verdict` rows of the device that ran it.
  The review subagents ran on another device (ADR-631 section 7), so their rows were elsewhere.
  It now also lists every verdict of the session's task that ran on another device of its workgroup, from the hub's registration of the task's operations and their signed results (`results.task_verdicts`), as `github.push` and `github.rerun` attribute commits and pull requests.
  A verdict of another task on another device stays out of the answer, as before.
  When the hub cannot be read, the task has more verdicts than are read (the newest 1000), or a registered verdict does not open, the answer says so with `truncated`, never as a silent gap.
- The hub still cannot start the review subagents itself (section 6, "Review runs"; section "Later").
  A child session starts only from a `subagent.request` whose prompt is the parent device's sealed `operation.params` event, which the hub cannot write (end-to-end encryption).
  The child's device (`agent_runner.subagents.remote.placed`) starts only from such an event.
  Starting the reviewers on the hub needs a start path on the runner for a child the hub orders, with a runner version that names it (E-89).

## Addendum 2026-12-21: fewer GitHub reads and no turn that only holds a job back (task T4 of the second live test)

The second live test of the mode (task 01a2977e, DFXswiss/agent#1880) found two causes of delay outside the machine itself.

- **The account's quota.**
  On 2026-12-21 the GitHub account of the sessions ran out of its quota at least four times; operations waited up to about 25 minutes, review reads among them, and one review was lost because the head moved meanwhile.
  The sessions read the state the hub's reader already keeps (ADR-1137).
  - The hub answers `GET /v1/device/core-pulls/{owner}/{name}/{number}?session=<id>` (`agent_hub.pulls.device_pull`, right `device:wg`, read audit `read.device.core_pull`) for a session of the core organization placed on a device of a workgroup of that organization.
    A session of another organization gets `not_core`: as `agent_hub.pulls.tasks.check_pull`, the hub names a pull request in the clear only for the core organization.
    It answers the pull request's state, draft, title, branches, head, the base commit of its merge state, GitHub's merge state and the CI of its head.
    It answers only while the newer of the row's read and the repository's last complete reconciliation (ADR-1490) is at most 120 seconds old, the reader is `ok` and an open pull request has GitHub's merge state of exactly its head.
    It also needs the session's task to have no write whose effect the reader may not have read yet: a push, a rebase, a change of a pull request or an issue, a dispatch, a re-run or a merge still running, or finished after that state less 5 seconds (`kept` true).
    Else it answers `kept` false with the reason, and the device reads GitHub as before.
    The hub decides all of it (E-76); the device only carries out the answer.
  - `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` (`agent_hub.pulls.routes.get_pull`) answers the same row to a person in the web with the user's rights and no freshness rule; a device has neither those rights nor a use for a row it cannot trust, so the device read is a route of its own that reuses that route's path patterns.
  - A brief `github.get_pull_request` of the session takes that answer and makes no request to GitHub (`agent_runner.github.hubpull`); `hub_read_at` names the age of the state (only for a guest with the contract change `HUB-PULL-STATE`, HOT-23), and `mergeable_state`, which the contract marks as display only, is the hub's word (`dirty`, `draft`, `unstable`, `clean`; `unknown` when closed).
  - Only the hub's `kept` false, and the `404` of a hub of before this route, send the read to GitHub as before.
    A hub out of reach, `429` or `5xx` fails the read `hub_unreachable`, which the pipeline retries (as `loki.query` does); another refusal or an answer outside the contract fails it `upstream_error` - never a silent read of GitHub (ADR-820 section 4).
  - Rule [E-93](../KONZEPT.md#e-93) (only the central synchronizer reads GitHub): a session's own GitHub reads are a gap [KONZEPT part D](../KONZEPT.md#d-offen) already lists; for `kept` false they stay as they are, so this change only narrows that gap.
  - Not taken from the hub, and why:
    `github.list_reviews` answers GitHub's review objects and the platform's verdicts, which the hub does not keep (`hub.core_review` holds the A38 comments only; task T2 changes that operation).
    `github.get_checks` names every run and status, and with `wait_seconds` it already waits on the hub's webhook feed with a ten-minute fresh window (ADR-798).
    `github.bundle` fetches Git objects, which only GitHub serves, and its resolution of a commit named by its SHA is already answered from the response cache.
- **Turns that only wait.**
  The machine gives a job only while the task's main session has ended its turn (section 3; while the hub leads its turn on that pull request, ADR-3486), so every turn that starts only to wait can hold the next job back.
  - The turn-end guard of ADR-497 (`agent_runner.github.moved_target`) answered "The pull request's own GitHub checks have not run yet: they wait for Review 1." at 07:36Z as a wait for the target branch: its pattern of tests left undone matched alone inside the patterns that join it to the moving.
    The pattern is one group now, and the sentence is a test case.
  - The hub decides the turn rules of this mode and sends them with its entry of the section `task_modes` (`turns`, `agent_hub.coordinator.turns`; E-76): `answer_turn_end` false, `quiet_operations` `browser.close`, `mac.release`, `subagent.stop` and `workvm.release`, `wake_on_stopped_child` false.
    Amended by the addendum "The hand-back": none (null) for a task that keeps a hand-back while the machine drives no open pull request of it.
    The device keeps them (`runner.task_mode.turns`, runner migration `20261221181125_task_mode_turns`) and carries them out; it holds no mode name and no list of its own, and every other mode gets null, for which it does as before.
  - The turn-end guard answers no turn end of such a task (`answer_turn_end` false): the hub's next job continues a session that stopped early, because a review of its head finds the unfinished work and the job `fix_review` follows.
    A case of ADR-497 is still counted (metric) and reported (`runner.alert`) as that ADR decides; only the answer is left out (`unanswered` in the log).
    Since ADR-1316 P9b the hub decides such a case `final` `unanswered` (`agent_hub.movedtarget.store`): it is counted by the guest's report `session.target_moved` and audited as `session.moved_target`, and the device carries out only `quiet_operations` and `wake_on_stopped_child` (see ADR-497, amendment of 2026-12-21).
    Amended by the addendum "The hand-back": a task that keeps a hand-back while the machine drives no open pull request of it gets no turn rules (null), so its turn ends are answered as for a task without the mode (since ADR-1316 P9b by the hub's moved-target decision, which reads the same condition, `coordinator.store.normal_turns`).
  - Neither the end of a quiet operation nor the end of a child the session stopped itself wakes the session (`agent_runner.pings.wake`, `pings.note.quiet`); the ping stays and the session sees it with its next prompt.
    The end of a child it waits for, its reviewer above all, and of every other operation wakes it as before.
- **Runner version.**
  A runner of version 7 ignores the turn rules and reads a core pull request from GitHub, so this addendum raises `RUNNER_VERSION` to 8 (E-89, `agent_hub.device.runner_version.RAISES`, kind `rule`); the hub's `MINIMUM` stays 6 (ADR-1932), and the release gives its runners first, then its hub (platform-release.md section 1.2).

## Addendum 2026-12-21: no silent stall

The second live test of the mode (task #2369, DFXswiss/agent#1880) stalled for over an hour.
The device that handed the job `review_1` for head `bf04fbf` (job `01a297b2-f6d8-781d-8305-a4eca26c7f72`, 08:23Z) went away (`device_short`, 08:48Z) without reporting the delivery.
Section 3's rule "decides only while ... its current job was delivered" held the machine with no reason recorded, although the Review 1 comment of the head was posted at 08:28Z.
A new session took the job at 09:45:52Z (audit seq 16890399).

- **The delivery wait.**
  A job not confirmed within `DELIVERY_BOUND` (15 minutes, the bound the hub's supervision gives a wake for its delivery, `agent_hub.supervision.rules`, ADR-1490, reused) no longer holds the machine silently (`machine._unconfirmed`).
  - When the head carries the job's result - a review comment of its run posted after the job - that counts as the delivery, at the job's own time, and the machine decides on.
  - Otherwise the job becomes `overdue` once: the hub audits it and tells the device of the newest main session again; it stays listed for every newest main session whose turn has ended, and while the hub leads also for one whose turn runs (one prompt per session with every due job, ADR-3486; the same session takes a job once).
    Amended by [ADR-3370](3370-a-job-no-session-takes-starts-a-session.md): the device is told again without an end, at growing intervals.
- **The wake.**
  A job that is not delivered while the task's newest main session ended (`stopped`, `failed`; not `stopping`) or the task has none starts one main session per job (`store.wake`, `Order.woken`).
  Amended by [ADR-3370](3370-a-job-no-session-takes-starts-a-session.md): a further one starts when that one ended without taking the job, and a session that rests beside its job for one hour is replaced.
  The start is ADR-1517's (`agent_hub.openpulls.store.start_main`, reason `platform_open_pull`, which takes over the prompts its predecessor did not deliver); ADR-1517's own guard leaves a task in this mode to this driver (its rule 2), so no pull request gets two starts.
  Amended by the addendum "The hand-back": the guard decides a pull request the task handed back as for a task without the mode, and both starts read the task's newest main session under its prompt lock, so a session one of them started holds the other.
  As ADR-1517's guard, it waits until the session ended at least `GUARD_AFTER` (10 minutes) ago, so HOT-51 and the conflict watch start their own attempts first and a person who just stopped the session can still act.
  Such a session (`store.gone`), or none, also counts as one whose turn ended (section 3): a session that ended after its job was delivered gets the head's next job, and that job its start.
  The task's prompt lock and row are only tried; a held one is tried again by the next pass (ADR-1191 section 3).
  They are taken only once everything read before says that a start is due, because the row brings the global audit lock with it.
  The newest main session is read again under those locks, so a session a person's prompt started in the meantime gets no second one beside it.
  A task closed in the meantime gets no start: unlike ADR-1517's guard, which reopens a closed task, the mode's sweep never takes a closed task, and closing it is a person's decision.
  This closes the item "The hub starts a main session for a waiting job" of "Later" and replaces the bullet "An ended main session" of section 6.
- **The audit of every job.**
  The row of every new job names its kind and head (`task.mode_driver {mode, step, job, head}`), also when the step stays the same (a new head that restarts `review_1`).
  A job that stays unconfirmed gets one row with `reason` `undelivered`, a wake one with `reason` `session_ended`, the reason field of the reasons of `start` (section 2).
- No new rule, refusal or gate: the steps, the waits of section 4 and the jobs are unchanged.

## Addendum 2026-12-21: every silent wait names its reason

Item 6b of the report of the second live test (task #2369): the driver sat about 4 hours in `checks` (10:07Z to 14:12Z) with no reason recorded, while auto-merge read the pull request as `not_read_yet` and `read_failed` `not_configured`.
The same wait came back on DFXswiss/agent#1899 at head `cf2c631` from 16:44Z (`pr.auto_merge` rows 17171715 to 17186412).

- A step that waits without a job names why on the state (`wait_reason`, `wait_code`, `wait_read`), as `start` does since section 2's reason of `start`, and each new reason or code is audited once as `task.mode_driver {mode, step, reason, read_code?, read_*?}`; a changed time or count of the same failed read is kept on the state and writes no row.
  The row of a new step or job carries no reason: the reason is a row of its own after it, so every entry into a step still counts as that step in the measurement.
- `checks`: auto-merge's read reason of facts the hub may not decide on (`read_failed`, `read_throttled`, `not_read_yet`, with the failed read), else `light_missing` while a light workflow of the lifecycle has no run on the head.
  Else `checks_held` when no check of the head is red yet the checks are not green (a failed A38 verdict status, a skipped or neutral run, the gate's hold) and none has yet to end, else `checks_pending`.
- `conflict`: `auto_fix` while auto-fix (ADR-1088) orders the fix, `conflict_list` while the hub's list of the files of both sides is not built (ADR-1469).
- After the job `rerun`, or while the hub re-runs the head itself (ADR-1661): `rerun_pending` while the re-run has not shown (ADR-1467).
- `turn_open` while the session's turn runs during such a wait: the machine decides nothing then (section 3), so the reason before may no longer hold; once the turn ended the step names its own reason again.
- A step with a job needs no wait reason: the job, audited with its kind and head (addendum "No silent stall"), is the reason; a new job or step clears the wait reason.
- `observe` names no reason: its wait for a carried-over review or a scope is bounded by `CARRY_WAIT` (ADR-1468, ADR-1476) and ends in a job.
  Amended by the addendum of 2026-12-22: a head without change waits in `observe` with the reason `no_change_yet`.
- No new rule, refusal or gate: the steps and the waits of section 4 are unchanged; the reasons only make the waits visible.

## Addendum 2026-12-21: every open pull request

In this task's own run (task `01a29823`), once DFXswiss/agent#1944 was opened at 17:22Z the driver followed only it (section 2: the task's pull request is the highest number).
DFXswiss/agent#1899 - both reviews clean, checks green - got no closing job, and its closing comment was written by hand (comment 7921718825).

- The driver keeps every pull request of the task: the newest one's state stays the driver state's own, every other one's is kept under `others` by `owner/name#number`, and the same machine decides each open one in the same pass (`store.others`).
- When a newer pull request becomes the task's, the state of the one before moves to `others` (a closed one too), so it goes on from where it stood and never gets a job a second time (for example a second closing job or a review a carried one already gave); the newer one starts from its own state, its rounds its own.
- An older open pull request the driver sees for the first time - at the rollout of this addendum, or when a link to it comes later - is kept from the first decision that judges its head, once its session's turn has ended (while it runs, nothing is kept and nothing audited).
  When that decision finds both reviews of the head clean and its checks green, the pull request gets no closing job for that head: its closing step may have run before, by the hub or by hand (DFXswiss/agent#1899, comment 7921718825).
  Any other first decision is kept as decided: with a review or a check still missing the closing step cannot have run, so its closing job comes as always, as it does for a new head - except a new `hand_back` that would wait behind another job of the task, which is not kept and comes again in a later pass (`store._one_job`, below).
- Only the task's newest pull request gets new carry-over judgements (ADR-1468) and scopes (ADR-1476): their judges read and write the driver state's own head, so another open pull request never waits `CARRY_WAIT` for a judgement and a new head of it gets full reviews; every writer of the newest one's state keeps `others`.
  A review carried over or a scope written while a pull request was the newest still counts for its head once it is kept under `others`, in the machine and in `carry.covered` (the merge obligation of a merged one).
- The wait reason of each pull request is its own: auto-merge's read reason of exactly that pull request.
- The jobs that wait for a session reach it in one prompt, the oldest first (`notices.coordinator.listed`, [ADR-3486](3486-every-pull-request-of-a-task-is-driven-in-parallel.md)); the device's report of a delivery finds the job wherever it is kept (`store.delivered`).
- A pull request holds one job whose turn may still run at a time, as section 3 asks (`store._one_job`; until [ADR-3486](3486-every-pull-request-of-a-task-is-driven-in-parallel.md) a task did, Review 2 of #1958).
  Such a job is undelivered, or delivered to a session while the hub has received no `working` transition of that session since the delivery (`store._running`): the device reports a delivery as soon as the guest registered the prompt, before the session's `working` arrives, and a `suspended` session it resumed for the prompt reports `resuming` and `idle` before it.
  That hold ends at the latest `DELIVERY_BOUND` (15 minutes) after the delivery, also when no `working` comes; the newest `working` is read through the partial index `session_transition_working`.
  The decisions of a pass are taken in order, the newest pull request first; only a new `hand_back` waits while another pull request of the task holds such a job, and its state stays as it was.
  A job for the rows of the heavy runs that stale facts hide ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md) point 9) is handed over in no turn, so a new `hand_back` does not wait for it (amended on 2026-12-31).
  A pull request whose own decision failed in the pass still counts with the job it holds (addendum "One failing pull request stops no other").
  One rule keeps a delivered job whose turn may still run: a decision that does not keep that job (the same job, `store._keeps`) is not taken and its state stays as it was until the hold ends, whatever the machine did with the job.
  It may have dropped it - by `closed` (closed or merged), a new head or the start (no pull request the hub keeps) - or replaced it with a new job of its own pull request (a review result, an invalid record, a red light check, a write given back, a wait that ran out).
  A kept pull request that is closed, merged or whose link is gone is under the same rule before it is decided `closed` or dropped.
  So a closing job delivered just before the merge is not cut short; a change that keeps the job (a draft that becomes ready, a label the hub writes, `overdue`) is taken, and the job still holds.
  The mode switched off and the waits that ask a person are no such decision: without the mode the sweep decides nothing for the task, and every wait that ends in a new job (`REVIEW_WAIT`, `FIX_WAIT`, `CHECKS_WAIT`) is longer than `DELIVERY_BOUND`.
  The next pass decides it again, once that hold has ended; a `hand_back` that waits is no job yet and never counts as undelivered.
- The audit rows of a pull request besides the task's newest name its `number`; the newest one's rows stay as they are.
- A wake (addendum "No silent stall") starts at most one session in a pass: once a job of the pass started one, the later jobs of the pass wake nothing (a started session is no ended one).
- A merged or closed pull request besides the newest is decided once more - the step `closed`, audited with its `number`, once no job of it may still run (above) - and its state stays kept, not read again until it is reopened.
  Of one closed for 7 days only a marker stays (`store.CLOSED_KEPT`, `store._marker`), unless the hub carried its reviews over, which count for its merged head; the history of the mode's row keeps the rest.
  A reopened one starts over and gets its closing job, however long it was closed: the marker keeps it from counting as one seen for the first time.
  The pull requests closed since then are looked up in one statement for all of them; one that is no longer the task's (its link or its repository gone) drops without a decision.
- A decision keeps the global audit lock behind every read (ADR-1191 section 3): every pull request of the task is read and decided first, then the pass's one wake (a start audits its session), then the state's write and the audit rows of every pull request.
- No new rule, refusal or gate: each pull request goes through the steps of section 3 as before, except that only the newest gets new carry-over judgements and scopes (above).

## Addendum 2026-12-22: the chosen default

The owner's order of 2026-12-21 in the task "Coordinator mode end to end", the later decision the owner decisions of 2026-12-16 left open: "Turn the mode on for every task by default".
It amends [E-32](../KONZEPT.md#e-32) for this one mode ("auch nicht über eine Voreinstellung", recorded there as the addendum of 2026-12-21): `coordinator` may be preselected.
No mode is on by itself still (ADR-098 section 2): the default is a choice the creating person sees and makes, never one the hub makes.
Amended 2026-12-27 by the addendum "The default is a setting" below: a setting of the organization, empty by default, takes the place of the switch `coordinator_default`, which is gone.

- Behind the feature switch `coordinator_default` (`src/agent_hub/features.json`, contracts/changes/COORDINATOR-DEFAULT.md); the hub only publishes it in `GET /v1/config`.
- While it is on, the field "Working modes" of a new task in the web client starts with `coordinator` ticked whenever the hub's catalogue offers it (`web/src/ui/composer/Composer.tsx`, `defaultModes`).
  The person sees it and may untick it; the first change makes the field the person's own, and what is ticked at the send goes with the task as `modes`.
- While it is on, the agent tool's `task create` names `coordinator` with the task unless `--no-coordinator` is given (`src/agent_platform/coordinatordefault.py`); the answer names it among the task's modes.
- Every `task create` without `--no-coordinator` reads the switch first, also while it is off: one more request to the hub per creation.
  A failed read never fails the creation: the task is created with the modes given, without the default, and the answer names it (`warning` `coordinator_default_unread` with the read's error code) with one line on stderr.
- The default never makes a `task create` fail that succeeds without it: an agent that acts as a platform session (a main orchestrator made from a session, ADR-082 section 6) may not choose a mode, and the hub refuses the whole creation with `mode_needs_instruction`; then the tool sends the same request once more without the default's `coordinator`.
  That request keeps its task ID, its sealed events and its files, which were sealed, uploaded and committed once before the first request; the refused request created no task.
  A `coordinator` the person named is the person's own and stays refused for such an agent; the user's hosted orchestrator chooses for its user and keeps the default.
- The hub switches the mode on at the task's creation as that person's choice (ways `web` and `tool`, ADR-098 section 3), audited `task.mode_on` as before.
- Every other way to create a task is unchanged and chooses no mode: `task capture`, a task a sentence of an instruction creates, a task the hub creates.
- A task that already exists keeps its modes; the switch changes nothing for a running task.
- The switch goes on in an environment only after the hand-back below is merged (the orchestrator's order of 2026-12-22 on #2041).
  With the default, every new task gets the mode, also one whose pull request the state machine never gives a job: a repository the hub does not coordinate, or a role in which the hub keeps no pull request of the task (Reviews 2 of #2041 at a4736c1 and 759190b).
  Such a task waits in `start`, while the session's brief tells it to end its turn and wait for jobs, and the open-pull guard of ADR-1517 leaves a task in the mode to the hub: a silent stall.
  The fix is one rule on the outcome, not on the kind of pull request: when a task in the mode has ended its turn, takes part in an open pull request in any role, and the machine gives it no job, the hub sends exactly one job that hands the process back with the reason, and the open-pull guard counts the task as a normal one from then on.
  That rule is its own pull request, which must be merged before the switch goes on in any environment.
  That pull request is DFXswiss/agent#2144, the addendum "The hand-back" below.
- The owner's condition for switching it on in an environment is that merged hand-back and the evidence of one task that went from its implementation to a mergeable or merged pull request without any manual steering; switching it on is then the one line of `features.json` for that environment (CONTRIBUTING.md).

## Addendum 2026-12-22: the hand-back

The machine drives only the pull requests of section 2 (a link of role `created` or by the title, in a listed, coordinated repository).
A task in the mode that takes part in another pull request - one it pushed to, rebased, resolved, adopted or was asked to work on, or one of a repository the hub does not coordinate - got no job for it and sat in `start`, while its brief told it to end its turn and wait for jobs: a silent stall.
This addendum is one rule on the outcome, not on the kind of pull request or role.

- **The rule.**
  When the task's newest main session has ended its turn (`idle`, `suspended`) or is gone (addendum "No silent stall"), every open pull request the task takes part in that the machine does not drive (for it, or for another task its own link shares it with) gets exactly one job `hand_back` (`store.hand_backs`).
  "Takes part in" is a row of the task in `hub.pr_involvement` in a working role (`agent_hub.contexts.watch.WORKING_ROLES`), one pull request per opaque place `(epoch, tag)`; "open" is a link (`hub.pr_link`), if any, without an outcome, and a pull request the hub keeps that is open.
  The job names the reason: the machine's start reason of that pull request (`store.start_reason_of`) where a row of the place names it in the clear (`hub.core_pull_task`, written only for a listed, coordinated core repository), else `not_named` - the hub cannot name the pull request.
  A place no row names in the clear may be a pull request the machine drives through the task's title link, which has no involvement row.
  So such a place waits while the machine drives an open pull request of the task that no place of the task names in the clear, until a row names the place or no such pull request is left (`store.hand_backs`).
  A pull request of the task's own `created` or title link in a coordinated repository is the machine's once the reader read it, so a reason of the reader (`read_failed`, `read_throttled`, `not_read_yet`) counts only `READ_BOUND` (the supervision's bound of an unread pull request, ADR-1490, reused) after the task's newest working row of it; `not_tied`, `not_core` and `not_named` count at once.
  A wait of a pull request the machine drives is no outcome without a job; among them is `no_change_yet` of the addendum "No job for a head without change".
  It never hands back, because a pull request the machine drives is never a candidate of the hand-back (`store._DRIVEN` in `store.hand_backs`).
- **Once.**
  The hand-back is kept in the driver state's `others` under the place's opaque key `link:<epoch>:<tag>`, never by repository and number, with the repository and number where the hub knows them.
  A later pass gives no second job, and a row that names the pull request only later puts its repository and number on the kept state, without a job.
  The one exception is a kept hand-back the machine cannot read, which is given once more (addendum "One failing pull request stops no other").
  A pull request handed back stays handed back: while the hand-back is kept, the machine gives it no job (`store._UNHANDED` in `_PULLS` and `_WHY`), also once the reader reads it or a title link of the task names it.
  The state drops out once the link has an outcome or the hub keeps the pull request closed.
  A hand-back whose job was delivered and whose turn may still run is kept until that turn can no longer run, and holds another hand-back of the task meanwhile (since [ADR-3486](3486-every-pull-request-of-a-task-is-driven-in-parallel.md) no other job; `store._held_backs`, the rule of a kept pull request that is no longer open).
  It is a job like every other: after the machine's own jobs, once the turn of no other job of the task may still run (`store._one_job`), listed until it is delivered, a session started for it when the task's session is gone (addendum "No silent stall"), and audited `task.mode_driver {mode, step: handed_back, job: hand_back, head?, number?}` with its reason on the row after it.
  A job for the rows of the heavy runs that stale facts hide is not among these other jobs ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md) point 9; amended on 2026-12-31).
  A hand-back not confirmed within `DELIVERY_BOUND` becomes `overdue` once, as every job of the addendum "No silent stall": one row with `reason` `undelivered`, and the device is told again (`store._unconfirmed`).
  Amended by [ADR-3370](3370-a-job-no-session-takes-starts-a-session.md): it is told again without an end, at growing intervals, and a resting session that never takes it is replaced.
- **The job.**
  Its text (`texts.hand_back`) names the pull request - by repository and number where the hub knows them, else by the task's rows of it, whose ID is that of their operation - and the reason.
  It tells the session to run that pull request's process itself as without the mode (the repository's rules, Review 1, the light checks, the heavy runs the change touches with their rows, Review 2, Ready), waiting for what it starts inside its turn.
  The session's brief (images/harness/RULES.md, "Working mode: coordinator", point 4) says the same.
  Since #3125 that is the topic `mode-coordinator`.
- **A normal task from then on.**
  ADR-1517's guard (its rule 2, also the listing of its notices) and the supervision (ADR-1490, `facts.coordinator`) count the task as a normal one for a core pull request it handed back (`store.handed_back`); its other pull requests stay the hub's.
  A hand-back names its pull request by the repository and number its state keeps, or by its place, which an involvement row of the pull request names in the clear.
- **The turn rules.**
  While the task keeps a hand-back and the machine drives no open pull request of it, no job of the hub continues the task.
  So the hub sends it the turn rules of a task without the mode: its entry of the section `task_modes` carries `turns` null (`store.normal_turns`, `turns.of`), and the device answers an early turn end and wakes the session on the end of every operation as for every task.
  While the machine also drives an open pull request of the task, its next job continues the task, and the mode's turn rules stay.
  Extended by the addendum "An early stop no job continues": a task without any pull request gets them as well.
- **Limits.**
  A row that carries no pull request in the clear (a person's row, a row of an older device) is tied through another row of the same place where one carries it.
  A pull request of a workgroup gets a new place with a new epoch, and with it a hand-back of its own.
  That holds only for a place the hub cannot name: a place of a named pull request the task handed back already gets no second job, in whatever order its places come.
  The hub first names every kept place as this pass's rows name it, then reads which pull requests are handed back, then decides each new place: one of a handed-back pull request is kept under its own key with the kept reason, without a job, so no false reason is audited (`store.hand_backs`).
  Of several new places of one pull request in one pass the oldest gets the job and the others are kept with its reason, and none of them is kept while that job must wait (`store._followed`).
- No new switch, bound or refusal.
  The sweep (`coordinator.sweep`, not a route) reads at least two more statements per task, its newest main session (`store.newest_main`) and the open places of its involvement (`store._INVOLVED`).
  It reads the pull requests the machine drives (`store._DRIVEN`) and one reason per new place (`store._WHY`) besides.
  The guard's listing of its notices reads the hand-backs only of a task in the mode.

## Addendum 2026-12-22: no job for a head without change

Seen live on 2026-12-22 (task #2407): right after a task opened its draft pull request on the signed empty start commit (section "A task that changes a repository" of the harness rules), the hub ordered `review_1` of that head - DFXswiss/agent#2041 at `09f9515` and #2144 at `0367779`; the session skipped both jobs.
Such a head has no diff against its base: a review judges nothing, and the first real commit voids it anyway.

- **The fact.**
  The hub's reader also reads GitHub's `changedFiles` of a pull request, the number of files of its diff from the merge base with the base branch to the head, with the pull request itself (`pulls.graphql.PULL_QUERY`; no extra request), and keeps it with the head SHA of the same answer (`hub.core_pull.changed_files`, `changed_files_head`, hub migration `20261222223012_core_pull_changed_files`).
  GitHub computes the diff of a new head asynchronously and may answer its count as 0 until then (seen elsewhere: a tool closed such pull requests as empty).
  So the reader keeps a count only from an answer in which GitHub had computed the merge state of that head (`MERGEABLE` or `CONFLICTING`, `pulls.store.changed_files_of`).
  An answer with `UNKNOWN` keeps the earlier count, and the reader reads the pull request again while GitHub answers `UNKNOWN` (`reader._retry_mergeable`).
  The webhook hand-off moves the head without the count, and every `pull_request` delivery queues a read of the pull request, so the count of a new head follows after GitHub's computation; until then the head counts as not counted yet (below).
  A count of 0 for exactly the current head is a head without change (`machine.Facts.unchanged`): its tree is that of its merge base, as for the empty start commit.
  The facts build of auto-merge (`hub.core_pull_facts`) also reads the files, but it may come long after a new head (incident of 2026-12-22 in `automerge.hubfacts`), so the machine would order the job before it knew.
- **The machine.**
  A head without change gets no job in `observe`: no `review_1`, `review_2`, `conflict`, `rerun`, `fix_checks` or `closing`, whatever its reviews or checks say; `observe` waits with the reason `no_change_yet`, audited once as `task.mode_driver {mode, step, reason}` like the reasons of the addendum "Every silent wait names its reason", and `turn_open` while the session's turn runs.
  A new head with a change starts the steps of section 3 as before; its first `review_1` names the light checks (ADR-1478).
  While the reader has not yet counted the changed files of a newly observed head (`machine.Facts.change_read` false), the head waits at most `CARRY_WAIT` (10 minutes) for the count, without a reason, as for a carry-over judgement (ADR-1468); after it the steps decide as before, so a reader that cannot read never holds a head longer.
  Only `observe` waits so: a head that already got a job keeps it.
  A row the reader has not read since the migration has no count; its next read writes it.
  Until then it reads as not counted yet: a newly observed head waits at most `CARRY_WAIT` for the count, and a head observed earlier decides as before.
- **The hand-back of the addendum "The chosen default".**
  `no_change_yet` waits for the session's own first push, not for the hub: the hand-back rule, when it comes, must not count a task in this wait as one the machine gives no job.
  The addendum "The hand-back" keeps it so: a pull request the machine drives is never a candidate of the hand-back (`store._DRIVEN` in `store.hand_backs`).
- No new rule, refusal or gate: the steps, the jobs and the waits of section 4 are unchanged for every head with a change.

## Addendum 2026-12-23: the gaps of the evidence run of #2149

The evidence run of task #2609 on DFXswiss/agent#2149 (2026-12-22) showed four gaps; the hub's audit rows `task.mode_driver` of that task name the jobs and heads below.

- **The first `review_1` job of a head named no light checks** (22:41Z, head `123f23a`).
  The hub named them only while its last build of the pull request's facts said "no fork", and auto-merge had built none yet: its rows `pr.auto_merge` of the task read `not_read_yet` until 22:43Z.
  The job of a head that names them is its first (`State.lit`), so the head never got them; every later head had a build.
  The same happened on DFXswiss/agent#2159: its job `review_1` of 23:56Z at `9cc571a` named no light checks, and auto-merge read that link `not_read_yet` until its first build at 00:14Z.
  The job for DFXswiss/agent#2144 at `cfea41f` named them, because auto-merge had built the facts of an earlier head of that pull request already (a build of any head counts).
  Now `store.light_of` names them unless a build says the head is a fork's ([ADR-1478](1478-coordinator-light-checks-on-push.md), amendment of 2026-12-23).
  Check H4c of the hub still admits a light dispatch only for the head branch of the task's own pull request in the repository itself, so a fork's branch is refused there.
- **A light dispatch was refused although GitHub ran it** (22:57Z, head `fb2bbb7`, `platform-pr-check.yml`; run 51192021828 succeeded).
  The executor of `github.workflow_dispatch` read the run once, right after GitHub's answer, and a run GitHub did not list yet counted as one on "an unreadable head", which it cancelled or failed to cancel.
  Now such a run is neither refused nor cancelled, and the device reads it no second time: the operation succeeds and names in `note` that the run's head was not confirmed ([ADR-1259](1259-sessions-start-allowed-workflows.md), amendment of 2026-12-23).
  The hub judges the run's head from the runs and checks of the head it synchronizes, like every check of the head; a run that names another head is still cancelled and refused.
  The refusals of 23:41Z on another branch were dispatches without inputs, and both light workflows of DFXswiss/agent declare the input `head` as required, so GitHub refused them (`422`); every `review_1` job that names the light checks names the inputs `pr` and `head`.
- **A review was ordered on a conflicting head** (23:11Z, head `bc96745`).
  The machine took every merge state other than `conflict` as clean, also `unknown`: a push to the head or to the base makes the stored answer not current (`hub.core_pull.mergeable_current` false, `pulls.handoff`) until the reader reads GitHub's new one.
  Now the machine orders no review job while the merge state is `unknown` and waits with the reason `merge_unknown` (section 3, point 4a of `agent_hub.coordinator.machine`); a conflict, once known, is the job `conflict` with the hub's list of ADR-1469.
  The merge state is known while the stored answer is current for the head; GitHub's recorded base of the answer (`mergeable_base_sha`, its `baseRefOid`) does not follow the base branch's tip and is not compared with it.
  A read in which GitHub answers `UNKNOWN` no longer makes an answer that a base push cleared current again (`pulls.store._merge_state`): its head and recorded base are unchanged although the base moved.
  The wait is bounded by `MERGE_WAIT`, the delivery bound of 15 minutes (ADR-1490): after it the session gets the job `conflict` with the reason `merge_unknown`, merges the base with `github.merge_base`, and a merge that brings no new head asks the person after `FIX_WAIT` (`no_push`).
  A known merge state ends the wait at once, also while the session's turn runs, the head awaits a judgement or a Review 2 is unread (`_merge_known`); a later `unknown` waits anew for its own `MERGE_WAIT`.
  The audit's `reason` takes `merge_unknown` (`contracts/changes/ADR-1417.md`).
  Amended by the addendum "A review needs no fresh read" below: only a head whose last answer was a conflict waits.
- **The session posted the review comments the job asked the subagent to post** (both reviews of #2149).
  The job `review_1` told its subagent to post the A38 comment, and the profile `review` the session gave it is refused `github.comment`.
  The hub's own posting of a review comment (section 6) waits for the hub-started review runs (task T2): the reviewer's text and verdict are sealed for the hub, so only such a run can tell the hub that a pass was clean.
  That is larger than this amendment, so the job `review_1` now says what the job `review_2` says where the central policy governs it: the subagent runs under the profile `review` and answers with its comment, and the session posts it unchanged with `github.comment` and `a38_review`.
- No new refusal or gate; the switch `coordinator_default` is unchanged.

## Addendum 2026-12-24: the gaps of test (a) and test (c)

Test (a) of task #2633 on DFXswiss/agent#2204 and test (c) (2026-12-23) showed that the driver left a pull request waiting where only a message of a person moved it on; the hub's audit rows `task.mode_driver` of that task name the jobs below.

- **A review run that ended without a result was not ordered again** (Review 1 ended by the GitHub quota; a Review 2 whose start failed was ordered again only after the four hours of `REVIEW_WAIT`, 19:24Z to 23:27Z).
  The store now reads the task's subagents (`store.helpers_of`): whether one runs, and the newest state change of the main session or of a subagent.
  When none runs, no operation of the task is pending and `REVIEW_IDLE` (the delivery bound) passed since the job's delivery and since that change, the run ended without a result, and the review job is ordered again within `REVIEW_TRIES` (`machine._run_ended`).
  A pending operation - `accepted` or `executing` (`store.operating`, the states `PENDING_OPERATIONS` of ADR-1517's guard), for example the full suite of a `review_2` job's step 0b - keeps the run open, still bounded by `REVIEW_WAIT`.
- **A first review job beside a review that runs already** waits with the new reason `review_running` while a subagent that began after the step's start runs, at most `REVIEW_WAIT` (`machine._review_running`).
  While the hub leads, a review the session started itself since the newest push holds it too, also one from before the step's start ([ADR-3486](3486-every-pull-request-of-a-task-is-driven-in-parallel.md) point 10).
- **A conflict under auto-fix never reached the session** (15:41Z `auto_fix`, 15:42Z `merge_unknown`, then nothing until 16:20Z).
  Auto-fix now has `AUTO_FIX_WAIT`, twice the delivery bound; after it the session gets the job `conflict` once, and a job without a new head asks the person after `FIX_WAIT` (`no_push`), as without auto-fix.
- **An interrupted job changed its kind on recovery** (test (c): 41 minutes, and `fix_checks` instead of the interrupted step).
  When the session of a delivered job ended (`store.gone`) before the job was answered, the same job is offered again to the next session as a new order of the same kind, at most `REOFFERS` times (`machine._interrupted`); the driver's next sweep finds it.
  A `review_1` job offered again names no light checks: they were dispatched on the head with the first job (ADR-1478, `State.lit`).
- **A defect fixed only in the pull request's text left the head unchanged**, so no review of a new head followed: the review and fix texts now tell the session to give the same subagent the run once more, or a new one when the hub ended it after its verdict (ADR-4700 point 5).
  Amended by [ADR-4700](4700-a-turn-that-hangs-a-job-nobody-takes-and-a-review-without-a-device.md), amendment PR-5811: the hub ends every subagent whose job is done, so the texts name the new review subagent first and the instruction to the one that reviewed only while it still lives.
- **`fix_checks` for a check that is red on the base too**: the job text compares with the base branch's checks first, waits once for a red base, and merges a green base before it fixes what remains.
- No new refusal or gate; the switch `coordinator_default` is unchanged.

## Addendum 2026-12-24: The hub leads every pull request

The owner's order of 2026-12-24: the hub itself leads every pull request from publishing to merge, and no person and no orchestrator asks for a step.
The example of the fault is DFXswiss/agent#2488: after a clean Review 1 its session repaired to-dos instead of ordering Review 2, its light checks had not been started, and the pull request stood still for hours.
The machine of this ADR is extended; there is no second one.
Everything below holds only where the hub leads: since 2026-12-28 for the tasks and pull requests of a workgroup whose setting `hub_leads` is on (addendum "Whether the hub leads is a setting of the workgroup"), before that while the switch `hub_leads_pulls` was on; off, every decision is the one of the sections above.

- **Every open pull request of a task.**
  Before each pass, `coordinator.sweep` switches the mode on for the responsible task of every open pull request in a listed, coordinated core repository (`agent_hub.coordinator.enrol`; `hub.core_pull.responsible_task`, [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 6).
  The record names the way `hub` and the task's owner as its chooser, and the audit row `task.mode_on` has the hub as its actor.
  A task whose mode a person switched off stays off, and so does a task with the mode `monitor`.
  A pull request that waits for a person is led like every other one since [ADR-3398](3398-the-hub-leads-every-open-pull-request-of-a-task.md).
  The task of a running review of a release takes no working mode at all ([pull request records](../pull-request-records.md), "How a release is recorded").
  A device reads the way `inherited` for it, because an older device does not know the value `hub`.
- **Review 1 of a finished head at once.**
  The job `quick_checks` that came before it here is gone since [ADR-3486](3486-every-pull-request-of-a-task-is-driven-in-parallel.md).
- **To-dos and hints never hold a step.**
  Every review and closing job says that nothing is pushed to a head with a clean Review 1 and that to-dos and hints go into a later pull request (`texts.LEADS`).
  The exceptions are ordered by the hub: a merge blocker, a red check, a conflict, and the missing rows of the heavy runs.
  The last is one push that changes nothing but the CSV files with these rows, so the new head keeps Review 1 (ADR-3478).
  Review 2 of such a head is ordered also while the session's turn runs, once its light checks and its verdict `heavy test rows` are green (ADR-3478), and the session gets it at once (ADR-3486).
- **A conflict is ordered at once**, without the wait for auto-fix or for the list of files, also while the turn runs.
  Auto-fix (ADR-1088) leaves a pull request the machine leads to it.
  It takes the place of the head's own job that no session got yet; when the conflict ends without a new head, that job comes again (`machine._overtakes`, `_withdrawn`).
- **One conflict is ordered once.**
  A head whose conflict got its job gets no second one beside it, neither from the machine nor from auto-fix, whatever its label, GitHub's merge state in between or the machine's question to the person say since (`State.conflict_given`, `store.leading`).
  Amended by [ADR-3364](3364-a-job-nobody-works-on-is-ordered-again.md): the job itself comes again when nobody works on it.
  An order auto-fix gave before the hub led is waited for with the reason `auto_fix`, at most `FIX_WAIT`; then the machine asks the person with `no_push` (`machine._repaired`).
  Both sides read the other's order under the pull request's advisory lock (`autofix.store.repairing`).
  A clean merge state or a new head ends that conflict; a later one is a new conflict.
- **One task drives a pull request.**
  Of several tasks in the mode that opened it or name it in the title, only the responsible one gets its jobs, else the newest (`store.SOLE`).
  The others get no job and no hand-back for it, and the turn rules of a task without the mode while the hub gives them no other job.
  When the responsible task changes, the new one goes on from the state the one before kept for the same head (addendum "The way back").
- **A light run that only its time limit ended is started once more** by the flow of [ADR-1661](1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md); the machine waits `RERUN_WAIT` for it before it orders a fix.
  Amended on 2026-12-31 (#4696): so is one that a proven failure of a runner or of GitHub ended ([ADR-1467](1467-coordinator-triage-of-red-checks.md) section 2).
  Amended on 2027-01-01: when some of those runs pass and the others are still red, that is the same wait with its first begin (`State.limited`).
- **The wait for the checks has one deadline per head** (added on 2026-12-31, #4696).
  `CHECKS_WAIT` counts from the first time the head waited for its checks, not anew with every return to the step (`State.checks_since`).
  - Where nothing makes the checks green by itself, the job `ask` comes after `LIGHT_WAIT` (15 minutes) and not after 6 hours: they are held (`checks_held`), or light checks the hub owes have no run.
    For missing light checks those 15 minutes count from the later of the begin of that wait and the hub's newest start or recovery of them, within the `CHECKS_WAIT` of the head.
  - A head whose job `fix_checks` a session already got stays with that job for up to `CHECKS_WAIT` (6 hours) after its delivery, also while its checks are held or missing, so no `ask` comes after 15 minutes there.
    After that the job's own wait goes on (`machine._unpushed`); only where that wait would order the rows of the heavy runs at a head whose light checks are not green does the head wait for its checks instead (`machine._rows_over`).
  - When the recovery of a lost start brought no run either (`ci_lost`), the job comes at once.
  - The job is over as soon as a check of the head runs, and the head's steps go on.
  - Without the hub leading, the waits stay as they are.
- **Every wait has a named reason**, also the wait for a running turn, for a person, for Ready and for the merge (`machine.NAMED`).
  A wait without one for `SILENT_AFTER` (2 minutes) is an error: the reason `silent`, one line in the hub's log and one audit row.
  The tree of the merge conditions on the pull request's page shows the job or the reason in its entry `driver`, which is no condition of the merge (`contracts/changes/HUB-MERGE-REQUESTS.md`).

Limits:

- The enrolment follows the task's link: a pull request without a responsible task, or one of a closed task, is not led.
- Nor is one whose responsible task neither opened it nor is named in its title (a task that only pushed to it): the machine drives by those two links alone (section 2), so such a pull request is handed back once its task has the mode.
- Switching it on has no ramp: each pass takes at most `enrol.LIMIT` tasks until every one is led; switching the setting off ends the mode for all of them (addendum "The way back").
- A job that writes the head of the pull request the session's turn is on is ordered at once and read when the turn ends.
- A driven pull request keeps at most one undelivered job; the reason `other_job` names the wait of a `hand_back` alone.
- The IDs of the runs a time limit, a runner or GitHub ended come from the kept fact `check_details` (#2505); while a build names none, such a run is an ordinary red check.
- Review 2 holds the closing step as the machine did before; the merge itself is decided by the merge policy, not here.

Switched off again, the hub switches no further mode on; the modes it switched on go off again (addendum "The way back"; before 2026-12-31 they stayed on until a person switched them off).

## Addendum 2026-12-24: A draft without a change stands still for nobody

Review 1 of DFXswiss/agent#2620 found it: a task opens its draft on an empty first commit, the hub took it over within a minute, and the machine waited with `no_change_yet`.
When that session stopped before its first push, no job came, and the early-stop continuation and the guard of [ADR-1517](1517-no-open-pull-request-without-a-working-session.md) left the task alone because the mode was on.

- **Not taken over yet.**
  `enrol` takes a task only through a pull request whose head is not known to add nothing to its base (`store.UNCHANGED`, the fact of the addendum "No job for a head without change").
- **Every task in the mode, whoever chose it.**
  While the head of a pull request is known to add nothing to its base, the guard of ADR-1517 and the supervision ([ADR-1490](1490-the-hub-supervises-unfinished-pull-request-work.md)) count the task as a normal one for it (`store.left_to_task`).
  While that holds for every open pull request the machine drives for the task, the task gets the turn rules of a task without the mode (`store.normal_turns`).
  The first push with a change ends both, and the machine goes on.
  The machine still gives such a head no job, and it is still no hand-back.
  This amends the addenda "The hand-back" and "No job for a head without change", which left such a task to the mode.
- **A conflict the machine gives no job for** is ordered by auto-fix (ADR-1088) as before the hub led: a head on which the machine asked the person with `no_push` or `rounds` (`store.leading`, `machine.asks_on`) - unless that conflict was ordered on this head before (addendum "The hub leads every pull request").
- None of it reads whether the hub leads but the last point, so it also holds for the modes a person chose, which stay on after the hub stops leading a workgroup (addendum "Whether the hub leads is a setting of the workgroup").

## Addendum 2026-12-26: Work for another pull request holds no job

The owner's order of 2026-12-26: only work that can still change a head holds back its review, work for another pull request of the task never does.
On that day DFXswiss/agent#2798, DFXswiss/app#2427 and DFXswiss/wallet-api#285 waited `work_running` behind test runs of two other pull requests of their task, because the store asked for any operation of the task.

- While the hub leads, an operation and a running subagent count for one pull request alone (`store.work_on`): for the first job, for a review beside a running one and for a review run that ended without a result.
- The parameters of an operation are sealed for the hub and a `test.run` names neither repository, branch nor commit in the clear.
  So it belongs to the pull request its session worked on last when it started: the one whose head the session wrote (`created`, `adopted`, `pushed`, `rebased` or `resolved_conflicts` of `hub.core_pull_task`), or whose job the hub delivered to it, whichever is newer (`store.Touches`).
  A subagent with the profile `review` that did neither works on the job that was the task's newest turn to a pull request when it was created.
- Any other subagent that did neither holds no pull request, and neither do its operations but a push that runs: only its first push makes a head, and from then on it holds that one.
  On that day a development subagent for the follow-up of a merged pull request kept DFXswiss/agent#2666 and #2757 on `review_running`, although no review of them ran.
- Work the hub can tie to no pull request holds no first job of a head ([ADR-3486](3486-every-pull-request-of-a-task-is-driven-in-parallel.md)); it only keeps a job a session has from counting as ended.
  One exception, since 2026-12-31: a review the session just started itself and that read no pull request yet, for at most 15 minutes (point 10 there).
  A push that runs is such work until it ended, because its parameters do not say which pull request it writes.
  Amended by [ADR-3364](3364-a-job-nobody-works-on-is-ordered-again.md): the repeat of a delivered job waits for the task's other work too, until 15 minutes after its end and at most `CHECKS_WAIT` after the delivery.
- Only a review counts as a running review (`Work.busy_since`): a helper that writes the head holds its Review 1 (`Work.writing`, at most `AUTHOR_WAIT`), but no Review 2.
- A review run that ended without a result is judged by the state changes on its own pull request (`Work.quiet_since`): those of its subagents, and those of the main session while it works on that pull request.
- While the record decides, every review job names the profile `review`, also a Review 2 outside the central policy, so the hub knows each review.
  Without the record such a Review 2 posts its own comment and has no profile: a subagent created right after its job, which wrote no head, counts as the review.
- A session that pushed one pull request and then works on another one without a push holds the first for `OWN_TURN_WAIT` after its last write, at most `AUTHOR_WAIT` in all ([ADR-3486](3486-every-pull-request-of-a-task-is-driven-in-parallel.md)).

## Addendum 2026-12-26: A review needs no fresh read

DFXswiss/app#2458 stood finished at head `0cc70315` and got no Review 1 from the hub.
Its job `quick_checks` was ordered at 20:09:50 UTC, which needs a stored clean merge state of that head.
From 20:19:38 the machine waited with `merge_unknown`: a push to the base had cleared `mergeable_current`, and the reader that brings the next answer was throttled until 21:00:39.
At 20:24:19 seventeen pull requests stood at `merge_unknown` and five at `change_unread`.

- **A review is ordered from what the hub holds.**
  `store.facts` keeps the last answer for the head beside the state (`Facts.merge_last`), and an unknown merge state holds a review only when that last answer was a conflict, or while the hub resolves a conflict of the head.
  Then the wait and the base merge after `MERGE_WAIT` stay as they were.
  A conflict job given for the head holds its review no longer once a later answer for the same head was clean (`machine._conflict_stands`).
  A review of a head that turns out to conflict costs one review run; a review that waits for a throttled read stands still for up to an hour.
- **A throttled reader is no reason to wait for a first answer.**
  A head without any answer waits while the reader works, for at most `MERGE_WAIT`, and is then reviewed.
  While the reader cannot read (`Facts.unreadable`) it does not wait at all.
  A count of changed files of an earlier head then answers whether the pull request holds a change (`change_unread`).
  Nor does a review then wait for the facts that would name an earlier clean head for the reduced review (ADR-3099): it is the full review at once (`machine._awaits_reviewed`).
- **A late start is an error the hub shows.**
  A finished head that has no review job, or no run of its light checks after its clean Review 1, for `LATE_AFTER` is late (`machine._lateness`, `State.late`).
  The hub starts no light checks for the head of a fork or for a draft a person holds until a newer Review 1 of the head ends the hold, so none is late there (`store.light_absent`).
  `LATE_AFTER` is the delivery bound of 15 minutes (`DELIVERY_BOUND`): every wait the machine takes on purpose before a start (`MERGE_WAIT`, `LIGHT_WAIT`, `CARRY_WAIT`) ends by then, so a longer one is a defect and never a plan.
  The hub logs it as an error, writes one audit row `task.mode_driver` with the reason `review_late` or `light_late`, names the cause in the merge conditions of the pull request (`driver_late_<cause>`) and lists the pull request on the task's attention with the same cause (`pull_late_<cause>`).
  Since 2026-12-31 the alert rule `agent-hub-coordinator-standstill` fires once the count of the late starts, or of the waits with the reason `silent`, stays above 0 for 5 minutes.
  It reads the count of each cause and no single pull request, so one that ends while another begins keeps it above 0.
  The hub counts both from its kept states (`agent_hub.coordinator.standstill`) for its textfile, so a restart forgets none.
  A kept state counts only while the hub leads the workgroup of its task (`hubleads.on`), so switching the leading off ends the count at once.
  The mode of the task ends later: one the hub switched on with `coordinator.withdraw`, one a person chose only when it is switched off.
  One is enough, because the hub counted 15 or 2 minutes before it names either; the 5 minutes leave out what its next passes still repair.
  Whether the light checks of a head started is decided from the check runs and statuses GitHub delivers to the hub (`hub.core_check`, and `hub.gh_workflow_run` for the file of a run), so a throttled reader or another status on the head does not hide that they are missing.
  The workflow of a delivered run without a name is the one of its check suite in the mirror (`hub.gh_check_run`); until that is known the run claims nothing, so checks that run are not called late (`store.Delivered`).
- **Review 2 and the light checks.**
  Review 2 took the same wait on the merge state and is repaired with it.
  The hub plans the light checks of DFXswiss/agent and DFXswiss/app from its stored rows, without a read of GitHub.
  Where the platform's CI controller runs them, a draft without the label `ci` was skipped before its Review 1 record was read; [ADR-889](889-one-ci-start-rule.md) section 2 point 2 names the repair.
- Rejected: a second identity or token for the read, because it hides the quota instead of ending the dependency.

## Addendum 2026-12-24: An early stop no job continues

Review 1 of DFXswiss/agent#2645 found it: the early-stop check of [ADR-2194](2194-sessions-work-their-task-through-to-the-end.md) decided a case of a task in the mode `unanswered`, although no job of the hub continued it.
That held for a task without a pull request, and for a draft with changes whose session stopped before it had carried out the person's instruction: the hub's next job is then a review of a half-finished head.

- **The turn rules follow what the machine drives.**
  A task gets the turn rules of a task without the mode while the machine drives no open pull request with a change for it (`store.normal_turns`): it has no pull request yet, handed its pull requests back, has only closed ones or ones another task drives (`store.SOLE`), or its draft has no change.
  The moved-target decision, the early-stop decision and the device state read this one condition; it extends the addenda "The hand-back" and "A draft without a change stands still for nobody".
- **A draft with changes.**
  An early stop is `unanswered` only when a device handed the session a job of the mode after that turn ended, whose own turn is about to begin (`agent_hub.earlystop.store.handed_job`, read from the audit rows `task.mode_driver` of the task), or when no person ever instructed the session.
  The audit row has the time of the device's report, which can reach the hub only after the job's own turn ended; the row then says `begun`, because the hub knew that turn before the report, and the job counts as one handed before the turn ended.
  The row also says `begun` when another turn the platform began, for example a continuation, began and ended after the order while the hub does not know the job's own turn yet: it cannot tell the two apart.
  The job then counts as handed before that turn ended although its own turn is still to come, so the early stop of that turn may be continued once beside the job.
  Every other case is decided like that of any other task, with the same legitimate waits and the same bound of continuations: a job of the hub finishes no instruction of a person, which may name more than the pull request.
  A job that still runs in a subagent or an operation is such a legitimate wait, so the rest of the instruction is continued once no job runs.
  (Amended on 2026-12-31: until then any job since the person's last instruction ended the case, and what the instruction named beside was never continued.)
  The moved-target answer stays with the mode here: a moved base is the machine's own step.
- **The next job waits for the continuation.**
  While a case of the resting session is undecided, or its continuation is ordered and its turn has not begun, the machine counts the turn as not ended for the pull request it is on ([ADR-3486](3486-every-pull-request-of-a-task-is-driven-in-parallel.md); `store.continuing`, `agent_hub.earlystop.store.pending`), for at most `DELIVERY_BOUND` after the report.
  A device takes a job before a continuation, so without this wait the review of an unfinished head came first.
  A hand-back, an urgent job (a conflict, Review 2) and a job ordered before the person's instruction do not wait for the end of a turn; for the same time the hub lists the device none of them (`agent_hub.notices.coordinator.listed`).
  A job held so gets no hint of its own once the case is final: the device finds it with its next read of the notices.
- No new switch: the continuation and the wait are behind `work_through`, as the early-stop check is.
- Rejected: a continuation beside a job whose turn is about to begin.
  That job is the next prompt, and a second one would only hold it back; the end of its turn is judged again.
- The cost: a turn on a job that ends with words the guest reads as unfinished work gets a continuation too, at most two for each instruction of a person.

## Addendum 2026-12-27: A branch in a fork gets no light checks from the hub

DFXswiss/agent#2927, whose branch is in a fork, waited six hours in `checks` as `light_missing`, from 02:19Z to 08:21Z, and then got the job `ask`.
The hub never starts the light checks of a fork's head, since its workflow files would run with the repository's secrets, so nothing could end that wait.

- While a light workflow has no run on the head of a fork, `checks` names the reason `fork_head` instead of `light_missing`.
  It leads to no job: the page of the pull request and the audit row name it, and no session is asked.
- While the hub leads, that wait lasts at most `LIGHT_WAIT` (15 minutes) and shows its end (amended on 2026-12-31, gap G25 of [coordinator-investigation.md](../coordinator-investigation.md)).
  Then the reason is `person_merge` ([ADR-3371](3371-a-finished-pull-request-names-what-holds-it.md)), and the list of the open pull requests names a person as the one who acts next.
  Before, the wait had no end, and the list named the session, which can do nothing about it.
  - The bound is the time every light check gets for its first run, so a person who starts the checks at once is never named.
    It counts from the start of the step `checks`, also over passes whose facts cannot be read.
    When it ends during such passes, the first pass that reads the facts again names the person.
  - No job goes to the session: nothing it does ends this wait, so a job would come again for ever.
  - No check counts as passed: the step stays `checks`, and Ready and the merge need the same checks as before.
  - A task the hub does not lead keeps `fork_head` without an end.
- The hub does not move the change into a branch of the repository by itself.
  `CONTRIBUTING.md` leaves that to a person with write access, and a rule of security is not loosened for a report.
- Once the light checks have a run on the head, the step goes on as for every other pull request, and its limit of six hours begins then.
- The driver state keeps the wait (`fork_wait`): a pass whose facts cannot be read names that reason, but neither ends the wait nor asks.
  The job for the rows of the heavy runs ends the wait as a run does, because it comes only after every light check of the head passed (amended on 2026-12-31).
  From then on the head has the limits of every other pull request, also while its facts cannot be read.
  A state stored before that field has the wait when it names `fork_head` in `checks`.

## Addendum 2026-12-27: A session leaves the mode on

On 2026-12-26 a session switched the coordinator of its task off while the hub drove more than twenty open pull requests of it.
For the 22 hours until it was switched on again the hub gave none of them a job, and `enrol` never takes a task again whose mode was switched off.
This addendum follows an order of the orchestrator in the task of DFXswiss/agent#3303; it is not an owner decision.

- **The rule.**
  A session never switches `coordinator` off while the task has an open pull request, by neither way: the operation `task.mode` and the route `DELETE /v1/tasks/{task}/modes/{mode}` of an agent that acts as a session (`modes.routes.stays_on`).
  The hub refuses it with `403 mode_stays_on` and changes nothing.
- **What the session is told.**
  The operation ends `rights_denied` with `mode_rule=mode_stays_on` and the text to work on with the mode (`agent_runner.modes.executors.STAYS_ON`).
  It is no new error code of an operation, so no guest or client has to know one.
  An older runner does not know the hub's code: the mode stays on there too, but the runner takes the answer for a transport error, repeats the request three times and ends the operation `hub_unreachable`.
  So this change raises the runner version (`runner_raises/PR-3303.json`, kind `rule`, [ADR-1299](1299-no-work-for-a-device-below-the-minimum-runner-version.md)); the minimum stays as it is ([ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md)).
- **Which pull requests count.**
  Every open one the task created or names in its title, in a listed, coordinated repository (`store.has_open_pull`), also one it handed back or another task drives.
  A pull request of any other repository does not count, because the mode never drives it.
- **Who still switches it off.**
  A person in the web, the person's own agent and the person's hosted orchestrator ([ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md)), at any time; the hub when the chooser loses the right to write (`chooser_left`), and for the modes it switched on itself when the workgroup's setting goes off (`hub_leads_off`).
  A session also does once no pull request of the task is open.
- A session no longer switches the mode off on a person's word either: the person does it with one click on the task page.
- Every other mode stays as it was.
- No switch: the rule holds with the deployment of the hub.
- Rejected: a refusal that asks a person, because sessions ask nothing ([ADR-2911](2911-sessions-ask-nothing-open-steps-for-a-person.md)).

## Addendum 2026-12-27: The default is a setting

The owner's order of 2026-12-27: `coordinator` is no default of a new task until the mode is proven, and such a choice is a setting, not code.
It takes back the order of 2026-12-21 in the addendum "The chosen default" and amends its first four points and its last two; what that addendum says about sending, refusing and existing tasks stays.

- **The setting.**
  `default_modes` of the organization's setting of task handling ([ADR-1012](1012-task-handling-to-do-session-or-orchestrator.md) section 4) names the working modes the clients preselect for a new task.
  It is empty by default (`agent_hub.handling.settings.DEFAULT_MODES`) and takes only `coordinator`, the one mode [E-32](../KONZEPT.md#e-32) lets anybody preselect.
  Hub migration `20261227204500_org_default_modes` adds the column with that rule, so every organization starts without a preselected mode.
  Hub migration `20261228012000_org_default_modes_flat` narrows the rule to the two flat lists, because the first one let a nested list through.
- **Who changes it, and where.**
  An admin of the organization, on the page "Task handling" or with `org task-handling --set default_modes=coordinator` (`none` empties it), through `PUT /v1/orgs/{org}/task-handling`; every member reads it.
  It applies to the next new task, without a deployment, and is audited `org.task_handling`.
- **Who reads it.**
  The composer of the web client reads it with the preselected handling, in one request (`useHandling`), and ticks `coordinator` where the setting names it and the catalogue offers it.
  `task create` of the agent tool reads it for the organization of the workgroup and names the mode, unless `--no-coordinator` is given, which wins and asks the hub nothing (`handling.default_modes`).
  The hub itself chooses no mode by it (ADR-098 section 2).
- **A failed read never fails the creation.**
  The task is created with the modes given.
  The tool names it as `warning` `default_modes_unread` with the read's error code and one line on stderr; the composer says it below the choice of the handling.
- **The switch `coordinator_default` is gone.**
  Nothing but the two clients read it, and both read the setting now.
  A client of before finds no such switch and preselects nothing, which is the setting's default.
- No new switch: the setting belongs to task handling and is there while `task_handling` is on; off, no mode is preselected.
- Unchanged: the modes of existing tasks, and `hub_leads_pulls` of the addendum "The hub leads every pull request", by which the hub switches the mode on for the task of an open pull request.
- Rejected:
  - a setting of the hub for all organizations: the hub has no such setting a person changes on a page, and the defaults of a new task are the organization's already;
  - a setting of the workgroup: these are sealed events the hub cannot read or check, and a second place would decide what "Task handling" decides for the same form;
  - a table and a route of its own: one more request before each new task for one value.

## Addendum 2026-12-28: Whether the hub leads is a setting of the workgroup

The owner's order of 2026-12-28: whether the hub leads the pull requests of a workgroup is a setting of that workgroup, which an admin of the organization switches on and off at any time without a pull request.
Until then it was the feature switch `hub_leads_pulls`, which only a pull request changed (#3657).
This amends the addendum "The hub leads every pull request": what it says for the time the switch is on holds now for the tasks and pull requests of a workgroup whose setting is on.

- **The setting.**
  `hub.wg_hub_leads` keeps one row per workgroup (`wg_id`, `org_id`, `enabled`, `set_by`, `set_at`); without a row the setting is off.
  Switching it off keeps the row, which names the last change (rule [E-66](../KONZEPT.md#e-66)), and the row history keeps every change, as for `hub.auto_merge_release`.
- **Who switches it, and where.**
  An admin of the organization, in a section of the workgroup's settings page next to auto-merge, or with `agent-platform wg hub-leads --wg <wg_id> --on|--off`, through `PUT /v1/workgroups/{wg}/hub-leads`.
  Every reader of the workgroup sees the state there and with `GET /v1/workgroups/{wg}/hub-leads`.
  A change needs no deployment and is audited `workgroup.hub_leads` with `enabled`; the same value again changes nothing.
  It is refused on an archived workgroup, and for an agent that acts as a session (`403 mode_needs_instruction`).
- **Who reads it.**
  Each reader reads the setting of the workgroup of the task or the pull request it decides:
  - the coordinator's step, which reads it once per decision with the mode's row (`agent_hub.coordinator.store.STEP_ROW`), in the sweep (`coordinator.sweep`) and in the step an event asks for (`coordinator.step`, ADR-3487 point 5);
  - its enrolment (`coordinator.enrol`), which takes only tasks of a workgroup whose setting is on and reads nothing more while no workgroup has it on;
  - the flow of [ADR-1661](1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md) for the second start of a light run that only its time limit ended, by the workgroup of the pull request's responsible task; a pull request without a responsible task counts as not led;
    Since #4696 the same holds for a light run that a proven failure of a runner or of GitHub ended (`coordinator.store.timed_out_of`).
  - auto-fix ([ADR-1088](1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md)), which leaves a conflict to the coordinator where the setting of the workgroup of the pull request's responsible task is on (`coordinator.store.leading`); a pull request without a responsible task gets no such check, so auto-fix orders it as before.
    Amended on 2026-12-31: where another open task in the mode drives the pull request, that task's workgroup and mode decide (addendum "The way back", "One leader").
    A conflict the coordinator ordered on this very head while the setting was on stays the coordinator's after the setting goes off (`State.conflict_given`, a conflict job with `leads`, `machine.conflict_ordered_led`), so it is never ordered a second time.
    Every new conflict of a workgroup whose setting is off, and every one of a task whose mode is off or that the hub never led, is auto-fix's, as before.
    The one exception is a conflict job a session still works on after its task left the mode or was closed (addendum "The way back", "What happens to the jobs").
  - Every reader puts the condition (`agent_hub.coordinator.hubleads.on`) into a statement it runs anyway; auto-fix runs `leading` also while the setting is off, the same one statement, which reads the setting as a column.
  - The second start after a time limit that was planned while the hub led is stale at its claim once the reread pull request is no longer led: the setting went off or the pull request lost its responsible task (`prflow.live._revalidated`).
- **On and off.**
  On, the addendum "The hub leads every pull request" holds for the tasks of the workgroup.
  Off, the hub switches no mode on there, and every decision is the one of the sections before that addendum.
  The modes the hub switched on go off again, and those a person chose stay on (addendum "The way back"; before 2026-12-31 all of them stayed on).
- **The switch `hub_leads_pulls` is gone**, with its last reader.
  `GET /v1/config` no longer names it; a client of before reads an absent switch as off.
- The contract change is contracts/changes/HUB-LEADS.md.
- No feature switch: the setting holds with the deployment of the hub, and its default is off.
- The level is the workgroup, because the owner ordered it there; auto-merge's release of a workgroup (`hub.auto_merge_release`) is the model for the table, the route and the page.
- Rejected:
  - a setting of the organization: the owner ordered the workgroup, and a workgroup can be led while the others of its organization are not;
  - the feature switch beside the setting: two places would decide the same thing, and switching needed a pull request.

## Addendum 2026-12-31: The way back

Before this addendum the setting `hub_leads` switched off changed its own row only.
Every task the hub had enrolled stayed in the mode, where the machine repeated no abandoned job and no hand-back any more, while the guard of [ADR-1517](1517-no-open-pull-request-without-a-working-session.md) still left its pull requests to the hub: one of them could stand still for good, and no session may leave the mode itself.

- **The setting goes off.**
  The job `coordinator.withdraw` switches the mode off for every task of the workgroup the hub switched it on for (way `hub`), with the reason `hub_leads_off` and the hub as actor.
  The `PUT` wakes it after its commit, so the request itself never waits for the tasks; the interval of 60 seconds is the safety net.
  What a timed pass switches off without a signal of the task's own workgroup is logged as a loss of the event path (`coordinator_withdraw_lost`).
  The first pass after a start of the hub is excepted, and so is a task a signalled pass had to leave.
  Each task has a transaction of its own and is read again under its lock, and one that fails holds up no other.
  The transaction waits at most 80 ms for the audit lock and then only tries the task's row and the mode's row; while another transaction holds one of the three, the task is tried again after 0.2 seconds.
  A mode a person chose stays on, and so does every mode of another workgroup.
  Closed tasks are withdrawn too, so none comes back in the mode when it is opened again.
- **On again.**
  `enrol` takes a task again whose mode ended by `chooser_left` or `hub_leads_off`, never one a person or a session switched off.
  After these two ends the machine goes on from the kept driver state, whoever switches the mode on again (`modes.store.ENDED_BY_HUB`, `coordinator.store.resumed`).
  A delivered job counts as before, so a review whose helper still runs is not ordered a second time; the rounds and a conflict that had its job stay too.
  A job no session got ends, and the facts of the head give a new one.
  After a person's or a session's switch-off the machine starts over, as section 1 says.
- **A mode the hub switched on stays the hub's.**
  A person who switches the mode on for a task that has it already changes nothing, so its way stays `hub`, and it goes off with the setting.
- **What happens to the jobs**, whoever switches the mode off.
  A job no session got is no longer listed.
  A delivery reported afterwards is answered `404`, which the device takes as settled.
  A delivered job runs to the end of its turn, and its result stays on the head; the machine decides nothing more, so neither a second review nor a merge is ordered.
  While a session may still work on a delivered conflict job, auto-fix orders no second fix of that head (`coordinator.store.still_fixing`); this holds for a closed task as well.
  It ends with the session, with the end of the job's turn, with a new head, or at the latest with the machine's own bound for such a job.
  After the job's turn a later turn of the session, or an operation or a subagent of the task, still holds it, at the latest until `CHECKS_WAIT` (6 hours) after the delivery (`coordinator.store._on_conflict`).
  The driver state stays on the row (rule [E-66](../KONZEPT.md#e-66)).
- **The audit tells it for each pull request.**
  When the mode ends, whoever ends it, the hub writes one row `task.mode_driver {mode, step: observe, head, number?}` for each pull request it kept, without a job or a reason (`coordinator.store.end_rows`).
  These rows and the row `task.mode_off` are one append, so the audit lock is held for no second one.
  So the figures count a withdrawn job neither as lost nor, when it is given again, as doubled, and a standstill after the end counts as a wait.
  The row of the task's newest pull request names no number, as every other row of it: the parity comparison takes a number for a pull request besides the newest one (`prflow.parity_waits`).
  When the mode goes on, the reason of each wait that still stands is written again (`coordinator.store.went_on`), because a decision writes a reason only when it changes.
  A pull request that ended or got a new head while the mode was off gets no such row; the next decision names what it waits for.
  After a person's or a session's switch-off the machine starts over, so no reason is written again.
  A kept state never undoes a switch: the audit's own check judges each of these rows first, and one it refuses is logged and left out alone (`coordinator.store._auditable`).
- **The session learns it, and somebody is responsible at once.**
  The guard's order of a pull request the kept driver state names waits neither for its ten minutes nor for its hour, once per pull request and switch-off, and its notice begins with the sentence that the session leads the pull request itself again (`agent_hub.openpulls.store._left_by_hub`, `agent_hub.notices.pull.LEFT_BY_HUB`).
  The switch-off notes the task for the job `coordinator.step` ([ADR-3487](3487-a-finished-pull-request-is-decided-at-once.md) point 5), which orders the notice within a second (`agent_hub.openpulls.jobs.owed`).
  A turn that runs is not interrupted: its end notes the task again, and so does the end of the last operation the session waited for.
  When another task that drove the pull request leaves the mode or is closed, that notes it too, so the responsible session or the next driving task follows within the same second.
  The intervals of the sweeps are only the safety net, for a note a restart lost.
  This way needs the switch `open_pull_guard`, as the guard does.
- **A closed task.**
  Its mode row stays on, but the hub drives nothing for it, so the guard counts the mode only while the task is open.
- **One leader.**
  The machine drives a pull request for another open task in the mode once the responsible one is closed or out of the mode.
  While it does, the hub leads that pull request, and nobody else does (`coordinator.store.driven_by_other`): the guard orders nothing and hands no notice for it, the supervision wakes no session for it, and auto-fix leaves its conflict to the coordinator by the setting of the driving task's workgroup.
  Once that task leaves the mode or is closed too, the guard answers for the pull request again, and an order it still owes is told then.
  A responsible task that was never in the mode gets the guard's normal times then.
- **The responsible task changes.**
  The new driving task takes over the newest state another task keeps for the same repository, number and head (`store._taken_from`, `machine.handed_over`).
  The newest is the one whose last decision is the latest (`at`), the task's own included.
  So a task that drove the pull request before, for example one opened again, goes on from what another task did since, and from its own state when nobody did anything.
  Rounds, judgements, writes and a delivered review stay, so no review of the head is ordered a second time.
  A job no session got, and a fix, conflict or `ask` job of the earlier task, end; the facts of the head give the new task its own.
  The earlier task keeps its state with its time until the new one holds it or the head changes (`store._awaited`).
  A state of another head is never taken over.
- **Nobody waits for a mode's row while holding the audit lock.**
  A decision of the coordinator holds the mode's row from its start and waits for the global audit lock at its end; whoever held that lock and waited for the row would be in a deadlock with it.
  So every other writer of the row takes the audit lock first and then only tries the row; when it is held, the writer rolls its whole transaction back and begins again.
  The routes that switch a mode or report its driver state try again for 0.25 seconds, then answer `503 unavailable` with `Retry-After: 1`, and nothing has changed; that stays within their 500 ms.
  The switch-off of a chooser without write access tries again every 0.2 seconds for ten seconds, each mode in a transaction of its own.
  `coordinator.step` holds the row only while the mode is on.
- Limit: a Review 1 that a helper of the earlier task still runs is not work of the new task, so the machine orders it again once it saw no work on it for `REVIEW_IDLE`.
  While the hub leads, those 15 minutes count from the later of the job's delivery and the first turn of the new task's session, so the job comes again at once when both are older (`coordinator.store._lost`).
- No feature switch: the rules hold with the deployment of the hub, and the default of the setting stays off.
- Rejected:
  - the withdrawal inside the `PUT`: its time would grow with the tasks of the workgroup;
  - a job text of its own for the session: the guard's notice reaches the same session on the same way and is repeated until the head moves.

## Addendum 2026-12-31: The figures of named tasks

`agent-platform wg coordinator-figures` shows how the pull requests of named tasks went in a period, with the mode or without it, so a trial of the mode can be judged by numbers.
[coordinator-figures.md](../coordinator-figures.md) says what each figure means; the figures change nothing the mode does.

- **Computed outside the request.**
  `POST /v1/workgroups/{wg}/coordinator-figures` stores the question or shows its stored answer; the job `coordinator.figures` computes it, woken by the question.
- **Who sees what.**
  Every reader of the workgroup sees the figures of its tasks.
  The waits of the whole hub for the budget of GitHub count every identity and organization, so only a platform admin sees them.
  They are never stored with the figures, which every reader of the workgroup gets and the export of its organization holds; each answer to an admin reads them anew.
- **Errors and what is allowed stand apart.**
  A job, review or start of checks that came again on purpose is `repeated` and not `doubled`; a merge a rule of the repository allows before a review is `permitted` and not `skipped`.
- **A merge is judged by what stood when it was merged.**
  `hub.core_check` keeps one row per name, so a run after the merge hides the one that counted; the figures then read the mirror of GitHub, which keeps every run under its own ID.
  The history of the rows (`hub.row_history`) has no index by row, so a read there would pass every later change of every check of the hub.
  It is read only for the repository, its setting and the releases, and for the facts of the head.
  Of the repository only the saves that changed whether or since when it was listed, or whether it was coordinated, are taken.
- **The live functions judge the checks of the CI controller, also for the past.**
  `agent_hub.coordinator.atmerge` rebuilds the entries of one check as they stood at the merge and gives them to the functions that judge a head now (`hubfacts.check_lists`, `hubfacts.judged_lists`, `checks.checks_state`).
  Its own part is only what an entry can have been at the merge; where more than one answer is left it tries each and takes only what all of them say.
  A second decision beside the live one had kept differing from it in single cases.
  - Every other check keeps a judgement by the stored rows: the live decision asks for the check suites of ignored workflows, and no table keeps them for a past merge.
  - So does the verdict on the rows of the heavy runs, which stands in annotations of GitHub alone; a kept one, green or red, counts only when no later run or status may have changed it.
- **What only the facts of the head say.**
  The history of the facts is read from the merge until an hour after their newest build was taken, because a build is kept some minutes after that moment.
  Only the facts say that a green `agent/ci` was of the definition of the base, that a change was result rows alone, and which reviews the visual baseline carry kept.
  Where none of these holds how a check or a review stood, the merge is `not_stored` and never guessed, unless what is known already proves that it was skipped.
- **The audit row names the cause of a job.**
  A job `fix_checks` or `write_back` can come again on one head for another cause, which is no double; `task.mode_driver` therefore names it as a code (`cause`), with a digest for refused rows and never a name.
- **The command asks again until its answer is there, and that is no path of an event** (rule [E-105](../KONZEPT.md#e-105)).
  - The rule is about news: whatever alters what a user sees has to appear in the open app within a second, without a timer on the way.
  - Here nothing happened that a user waits to be told: a caller asks a question about the past, and the command waits for the answer to exactly that question.
  - No page of the app shows these figures, and no other part of the platform acts on them; a page that ever does needs a live frame.
  - The hub itself waits for no timer: the question wakes its job at once.
    Its interval of 30 seconds only finds a question an ended process left.
  - The wait is bounded: one request every two seconds for at most two minutes, each a read of one stored row.
  - The tool has no event path to use: only `browser frames` reads `GET /v1/stream`, and every other command that waits asks again in the same way.
- Rejected:
  - a frame of the stream for this answer: a new kind of event for every open app, for one command nobody has open;
  - a request that stays open until the figures are computed: it would pass the maximum of its endpoint.

## Addendum 2026-12-31: One failing pull request stops no other

- Before, one transaction decided every pull request of a task, so one that raised rolled all of them back in every pass, with only a line in the log.
  A kept state the machine cannot read or a statement that ran into its time limit was enough.
- **Isolation.**
  The mode's row is still held once per decision, and the state is written once.
  Within it every part that belongs to one pull request runs in a savepoint (`agent_hub.coordinator.failing.Failures.each`).
  These parts are its facts and its decision, what is read for its hand-back alone, the end of a kept one, whether the turn of its delivered job began, its closing record and the start of a session for its job.
  The pull requests share one savepoint for each part first, and only where one raises does each run again in its own; the log names the error of the shared run too.
  What all hand-backs of the task share, for example which places they have, is one part of its own: when it fails, all of them wait for the next pass.
- **What it costs.**
  A pass without a failure costs two statements for each part that has something to do, however many pull requests the task has: two parts always, the turns once a job was delivered, the others only when they apply.
  The start of a session is tried for one job after the other, so each job that waits for its delivery costs two statements more.
  While the hub leads, the search for the reviews to end is one part more, and their end another where there are any.
- **What a failing one keeps.**
  It keeps its state exactly as it is stored and gets no new job; the others go on.
  Its job still counts for a new `hand_back`, which waits while that job is undelivered or its turn may still run, and also while the state or the turn cannot be read.
  A job whose start of a session fails stays ordered, and the next pass tries the start again.
  That failure ends the starts of the pass, because the start for another job of the task would mostly fail for the same reason; the next pass begins with the job whose start failed least often, and of several that failed equally often with the one tried longest ago (`tried_at`).
  So a start that works again gets its turn, also when the count of every job stands at three.
  A closing job whose record cannot be written is not kept, because the job names the record.
  While the hub leads, it also keeps its turn for the heavy runs of the task (ADR-3486), for at most six hours after the order of that job, so no second pull request gets one beside it.
- **What belongs to no pull request.**
  The end of the reviews that gave their verdict (ADR-4700) is a part of its own: its failure is counted by itself, undoes nothing else and is audited, but shown on no pull request.
  Whether the turn of the main session hangs is read for all pull requests, so a failure of that read is one of the whole decision.
- **The way back for a state the machine cannot read.**
  Such a state does not recover by itself, so it stays as it is stored only for 15 minutes after the first pass that could not read it (`failing.UNREAD_WAIT`), in which a repaired hub finds it whole.
  Failures of another kind before that pass, for example statements that ran into their time limit, use up nothing of this wait.
  Then an open pull request goes on without it (`machine.rebuilt`) as if the job of the next missing review had just been delivered, because that review may be running.
  A result the hub holds moves it on at once, and a review is started again only once the run has ended or its longest wait passed, so no review is ordered twice.
  A state parked for another task that drives the pull request now is not bound to the 15 minutes: it stays until that task has taken it over or nobody awaits it any more (`store._awaited`), and when it cannot be read, that task takes it over through `machine.rebuilt`.
  When the other task leaves without it, the task that parked it goes on from it.
  After a clean Review 1 that review is Review 2, also while a light check runs again, when the unreadable state names a Review 2 of the head or a review of the pull request runs that started after the result of Review 1.
  Without either sign Review 2 waits for the light checks as always.
  A head without a change is observed again (`observe`) and gets no review.
  So is a new head whose changed files are not counted yet: it waits for the count as every new head does.
  The same holds for the head of the unreadable state itself when that state names exactly this pull request, was only observing it and names no job, no run and no start of a review, and while no review runs that may be for it.
  A review the session started itself is such a review as well, also while it waits for a device.
  What reads by itself stays: the rounds and their total (ADR-4718), and for the same head its carried reviews, its scope, the hub's own writes, its closing step, its age in the queue for the heavy runs and its wait for a red base.
  The last two go on through the same pass: the queue reads that age for the place it gives (`store.Decision.start`), and the wait keeps its start, the time used before and the red checks of the base it knew.
  A job `closing` no session got is lost with the state, so the head does not count as closed and the job comes again.
  Where the hub posts the closing comment itself, the job comes again only with the kept write of that comment for the head; where that write does not read or is missing, the job stays lost, because a second comment could follow.
  A closing comment the hub recorded stays the hub's also while it cannot write, so the session is not told to post it as well.
  What belongs to the head stays only where the state names the same repository, number and head, because two pull requests may have one head.
  A state without a readable repository or number passes on neither its reviews nor its scope nor its writes.
  It may still be of this pull request, so a review of its head counts as one that may be running, and none is ordered twice.
  A head it calls closed then still gets no second closing job, unless the hub's closing record alone counts, which no comment can repeat.
  Known limit: while the hub does not lead and comments decide, such a head stays `done` without a further job until its next push, because the job `ask` of a finished head exists only while the hub leads.
  A job `write_back` no session got comes again as well: its write counts as not given back yet.
  A pull request that was closed meanwhile becomes `closed`, and one the task no longer has is dropped.
  A hand-back is given once more, because nothing else continues that pull request; while it waits for another job it stays given up and its failures stay counted.
  A state parked for another task that drives the pull request now is not bound to the 15 minutes: it stays until that task has taken it over or nobody awaits it any more (`store._awaited`), and when it cannot be read, that task takes it over through `machine.rebuilt`.
  Once given up there it stays given up, also when the pass that would take it over fails in another way.
  When the other task leaves without it, the task that parked it goes on from it.
  Known limit: a session may get a job to fix the head or its conflict a second time.
- **A malformed key.**
  A state kept in `others` under a key that names no pull request (`store.pull_of`) costs that entry alone.
  It is counted and shown like a state that cannot be read, stays as it is stored for the same 15 minutes, and is dropped then.
  Its pull request, if it is still open, is decided as one the hub sees for the first time.
- **Counting and showing.**
  The driver state keeps under `failed` the failures in a row per pull request, with the class of the error, since when, and for a state that cannot be read since when that is so (`unreadable_since`), never the error's text, which may hold data.
  From the third on, the next step of the pull request is `step_failed` with that class, and one audit row `task.mode_driver` with that reason is written.
  The count stops at three, so a failure that stays writes nothing more, and the first decision that works removes the entry.
  The one exception is the start of a session while several jobs of the task wait for one: each failed try writes its time, at most one write per pass.
  Since 2026-12-31 the alert rule `agent-hub-coordinator-standstill` (addendum "A review needs no fresh read") also reads these entries as the cause `step_failed`, because the kept state of a failing pull request does not show the failure.
  Each entry that reached three counts once, also the one of the whole task; a pull request that has another cause as well counts for each.
- **The whole decision.**
  A failure of what all pull requests of the task share is rolled back, counted in a transaction of its own (`store.failed`) and shown on every pull request the hub leads for the task.
  This holds in both jobs that take the step, `coordinator.sweep` and `coordinator.step` (ADR-3487 point 5).
  An outage of the database is no failure of a task: it is logged and counted on none.
- **Other readers of the states.**
  The list of the jobs, the report of a delivery, the next steps of the open pull requests, the carry-over and the scope of a review leave out a state they cannot read and go on with the others.
  When the judgement of a carry-over or the scope of a review cannot be kept for one task, the reader's pass logs it with the task's ID and goes on with the next task (`failing.apart`); an outage of the database ends the pass.
  A report of a delivery that names the job of an unreadable state is answered `503`, so the device sends it again.
  What it says of the other jobs is kept at once: such a job would otherwise stay listed, now without the unreadable one, and be handed over a second time as another prompt.
- **Limits.**
  Several statements of one pass that each run into their time limit add up; no limit of the whole pass is set, because the pass of the next task starts after it in any case.
- The contract change is in contracts/changes/ADR-1417.md.
- No feature switch: it holds with the deployment of the hub.
- Rejected:
  - a transaction per pull request: the state of all of them is one row, so the others would wait for its lock, and one session gets the jobs of one pass together;
  - a savepoint per pull request for each part in every pass: two statements more for each of them, also when nothing fails;
  - starting an unreadable state over from nothing: the first review of the head would be ordered while the one ordered before may still run.

## Later

One line each, for separate tasks after the comparison with established systems:

- Done on 2026-12-21 (section 6): the hub writes the label `ci`, the closing comment and the review comments itself; Ready followed with #1939 on 2026-12-23.
- The hub keeps whether a repository's guard owns Ready (`lifecycle.auto_ready`) as a fact, so the closing job names the Ready step only where it applies.
- The hub starts the review subagents itself instead of the session.
- Review 1 and Review 2 in parallel where the rules allow it.
- A merge queue or batching of finished pull requests.
- The constants of section 4 as settings of a mode version.
- The hub starts a main session for a waiting job (as auto-fix wakes a task, ADR-1088 section 6a).
  Done by the addendum of 2026-12-21 ("No silent stall").
- Repositories outside the hub's reader.

## Consequences

- A task with the mode spends no model turn on sequencing: waiting, reading checks and verdicts, deciding the next step, counting rounds and asking at a limit are the hub's.
- Plaintext at the hub: the mode's state (step names, counters, times, the repository, the number and the head of the pull request, the IDs of the review comments), as ADR-098 §3 and ADR-1137 allow.
- A release with this change releases its runners first, then its hub (runner version 3, [platform-release.md §1.2](../runbooks/platform-release.md#12-a-release-that-raises-the-runner-version)).

## Alternatives considered

- **The driver of ADR-840 on the device**: refused by E-76 and E-88.
- **A new table for the machine's state**: `hub.task_mode.driver_state` exists for exactly this, with its history; a table of its own would add a migration and nothing else.
- **The hub writes on GitHub with the read-only App of ADR-1137**: it cannot write; the hub writes with DFX Agent's one App through its shared credential provider (D-1 for merges, settled on 2026-12-19, extended to the process writes on 2026-12-21, section 6).
- **The merge executor's writer makes the process writes too** (2026-12-21): refused, because the merge executor sends only the approved merge of the checked head and the merge of the base into it ([E-93](../KONZEPT.md#e-93) point 7); the coordination executor writes them on the same credential path.
- **The hub posts the reviewer's own text** (2026-12-21): refused, because the text reaches the hub only in the sealed parameters of the reviewer's operations and the hub keeps no text (E-67); the hub posts the record of a clean run from its facts instead (section 6).
