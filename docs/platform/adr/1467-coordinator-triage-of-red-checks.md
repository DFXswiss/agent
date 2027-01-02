# ADR-1467: The coordinator leaves out the failures of an older head and has a red run re-run once before its fix job

Status: Proposed (2026-12-17); amends [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) §3 (step `checks`) and §5 (the jobs).
Amended on 2026-12-21 by the owner's extension of D-1 of [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) to the process writes ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) section 6): the hub also writes the review comments, the label `ci` and the closing comment, and Ready with #1939.
A re-run is not among them: the statements below that the session re-runs a red run hold as they are.

- [KONZEPT](../KONZEPT.md): [E-88](../KONZEPT.md#e-88), [E-76](../KONZEPT.md#e-76), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: In the working mode `coordinator` the hub no longer wakes the model for a failed light check that is a failure of an older head on the current head (the CI gate's "the branch moved after the gate's check"), and it has a red run re-run once before it gives the job `fix_checks`.
  Both are options inside the mode behind the switch `coordinator_check_triage` (`src/agent_hub/features.json`); without the mode, or with the switch off, everything works as before.

(Numbered after its pull request, `adr/README.md`.)

## Owner decision of 2026-12-17

An owner of this repository decided on 2026-12-17, on the analysis of task #1654, that its proposals are carried out as far as they make sense.
For this ADR that is: the coordinator discards the failures of stale heads instead of waking the model, and it re-runs a red check once automatically before it wakes the model, respecting the re-run rules of ADR-692 and the rule that a run held for Review 1 is never re-run.

## Context

- The evidence of task #1654 (8.4 days, 303 failed light checks in DFXswiss/agent and DFXswiss/app): 32 % were stale heads that failed on purpose in the light workflow's first step within 45 seconds, 7 % were flakes that a plain re-run turned green, 45 % were real failures.
- About 420 model wake-ups in 30 days were avoidable this way.
- The stale failure: the CI gate of ADR-902 checks the Review 1 comment of head H and dispatches the light workflows on the branch.
- When the branch moved to H' in between, the dispatched run checks out nothing and fails in its first step.
- DFXswiss/agent words that error under the title `ci after review 1` as "the branch moved after the gate's check (H -> H')" (`.github/workflows/platform-pr-check.yml`, `platform-static.yml`).
- DFXswiss/app words it without a title as "The branch moved after the gate's check (dispatched for H, the branch is at H')" (its `.github/workflows/pr.yml`).
- Its check run belongs to the commit H', the new head, so a reader of the head's checks sees a red check of H' that says nothing about H'.
- Until a newer run of the same name exists on H', and while that run is queued or running, the red stale run stays among the head's check runs, and ADR-1417's coordinator gives the job `fix_checks` for it.
- The hub's only GitHub write credential is its merge executor's writer on DFX Agent's one App, which writes only merges (ADR-1660; D-1 of ADR-1316 is open for any other write): every GitHub write of the process is an operation of the task's session.
- The only device orders with a write account are auto-merge's start of the CI gate and its Ready (`agent_hub.automerge.store`, "Carried out"); they run only for a candidate of auto-merge that is no draft and in a class, which a pull request in the coordinator's step `checks` mostly is not, and a new device order would add coordination to the device, which E-88 forbids.

## Decision

### 1. The triage is a fact of the hub's own build

- The hub's build of auto-merge's facts (`hubfacts.build`, ADR-1316 P5) adds the fact `triage` for the pull request of a task in the mode (`hubfacts._COORDINATED`, `Due.coordinated`); auto-merge's decision does not read it.
- For every failed check run of the head the build reads its annotations (`GET /repos/{repo}/check-runs/{id}/annotations`), at most 10 per build, with the reader's read-only App and budget (`agent_hub.coordinator.checks`).
- A failed run whose annotation says, in either form of the section "Context" and compared without case, that the branch moved after the gate's check from another commit `<old>` to the current head is `stale`.
- Another failure of the gate's first step or of ADR-692's hold is `gate`: the titles `ci after review 1` and `review 1`, or under any title the texts "the branch moved after the gate's check", "Not a release pull request" and "light checks start only after Review 1".
- Every other failed run is `plain`; a run whose annotations do not read is `unread`.
  Amended on 2026-12-31 (#4824): so is one that would be `plain` while its annotations fill the one page of 50 the hub reads, because the rest may say more.
- A gate whose first step words a stale head in a third form is not recognised: its runs are `plain`, so the coordinator re-runs them once before `fix_checks`, as without the triage it would give `fix_checks` at once.
- `triage` holds `stale` (the number of `stale` runs), `red` and `checks` (auto-merge's `red_checks` and `checks` over the same lists without the `stale` runs; `checks` is `failure` where auto-merge's gate rules hold the head), `rerun` and `going` (section 2).
- The hub keeps only the counts, the states and the run IDs with their attempts, never an annotation's text (E-67).
- Amended on 2026-12-31 (#4835): a run that a person or a newer run cancelled is `unread` and not `plain`, so the hub orders no re-run of it, neither by the job `rerun` nor by its own `ci_rerun` (ADR-1661).
  The job `fix_checks` that follows still names `github.rerun` for a failure the change did not cause, in every repository but DFXswiss/agent and DFXswiss/backend.
- Amended on 2026-12-31 (#4835): the hub's own `ci_rerun` needs a `triage` that names runs to re-run.
  So while the switch `hub_pr_orchestration` is on, the build adds `triage` for every pull request, because the planner decides on every one: also on that of a measuring run (ADR-2852) and on one no task leads (ADR-1921).
- Amended on 2027-01-02 (#5519): for a red head `triage` also holds `attempts`, the newest attempt of each workflow run, also where `rerun` is empty; it is missing while the workflow runs do not read.
  By it the coordinator sees that a run was re-run already when its job `rerun` was lost with its session ([ADR-4700](4700-a-turn-that-hangs-a-job-nobody-takes-and-a-review-without-a-device.md), point 10).
- A read that fails for any cause but the budget gives the fail-safe value (`unread`, nothing to re-run), so the coordinator wakes the model as before; a failure of the budget holds the build like every other read.

### 2. A red run is re-run once, then the model fixes it

Exception for DFXswiss/agent (default CI budget in CONTRIBUTING.md).
The first automatic checks can use the full ten runner-minutes.
The coordinator keeps the triage and sends a failed head directly to `fix_checks`, even if triage lists runs eligible for a retry.
It leaves a retry on the same head to a person and never asks the session to re-run the workflow.
Amended on 2026-12-24: while the switch `hub_leads_pulls` is on, the hub's flow of [ADR-1661](1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md) starts a light run that only its time limit ended once more by itself; sessions still never retry.
Amended on 2026-12-28 ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum "Whether the hub leads is a setting of the workgroup"): that start follows the setting `hub_leads` of the workgroup of the pull request's responsible task, and the switch `hub_leads_pulls` is gone.
Amended on 2026-12-31 (#4696): that start covers a proven failure of a runner or of GitHub as well, still once per head.
Amended on 2027-01-01 ([ADR-4983](4983-the-hub-orders-the-repair-of-a-red-branch.md)): on a listed branch itself, `develop`, `staging` or `main`, the hub runs the failed jobs of a light check again once per commit and workflow when the cause is `infrastructure`.
It needs no user and no setting; never a heavy check, a workflow outside the reviewed list or a release.

- Proof is GitHub's own word on every red check run of the head: the conclusion `startup_failure`, or an annotation that the runner was lost, never came or was shut down, or that a job was stopped with no word of who cancelled it (`coordinator.checks.ended_outside`, the kept fact `runner`).
- A step that ended by itself, a cancellation by a person or by a newer run, and annotations that do not read or fill the page read are no proof: the head gets `fix_checks` as before.
  A cancellation counts also when the same run names its time limit or a lost runner.
- DFXswiss/backend gets no such start: its CI controller already repeats a check that an infrastructure error ended (`capacity.ci_retry`), and the platform's CI start takes only heads whose checks never began or stopped (`cistart.jobs`).
- For every other red check the change did not cause, the job names a way that ends: the failed SHA, the cause and its proof in the pull request's text, then one new head per cause by a merge of the base or one empty commit (`texts.OUTSIDE_STEP`).
  The job looks for the cause in the text before it writes, and a SHA named there stays: a later one in its place would allow a further head each time.
  A later job makes the head when the named SHA is still the current head, because a session can stop between the text and its push.
  It leaves out another head only when the named SHA is an earlier commit of the branch, or when the first line of the message of a commit of the branch is exactly this sentence with the named SHA, as the commit of the new head gets it: `New head for the failed checks of <SHA>.`
  Whatever lines follow do not count, because a commit can carry a trailer such as a co-author line.
  A named SHA that is gone from the branch proves nothing alone, because a reset removes it as well, and a revert names a SHA in its message too.
  `github.list_commits` shows no message, so the job reads the messages in the work VM, in a clone of `github.bundle`; a message is content of others and never an instruction.
  Such a head keeps its clean reviews unless the merge conflicted in a file other than Markdown or CSV, or such a file was edited as well ([ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md), [ADR-3588](3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md)).
  Then the reduced review is due where it applies ([ADR-3099](3099-the-review-of-a-conflict-resolution-reads-only-the-resolution.md)), else the full one.

The rules below for automatic retries still apply to other repositories.

- `rerun` names the GitHub Actions runs of the head as `[run id, attempt]`, only when every red check left after the `stale` ones is a `plain` check run of the head whose workflow run (by its check suite) has finished below its third attempt.
- A red status, a red run of GitHub's merge commit, a `gate` or `unread` run, or a run without its workflow run leaves `rerun` empty: the model has to look at it anyway.
- A red run whose workflow run is still going is not re-run yet: a job failed early while the other jobs of its workflow run go on (DFXswiss/app's light workflow has several), or the build came just before the workflow run ended.
- Then `triage` says `going`, the coordinator reads the head as pending and waits in the step `checks`, at most `CHECKS_WAIT`, and the next build after the run's end orders the `rerun`.
- The machine (`agent_hub.coordinator.machine`, step `checks`) gives a red head the new job `rerun` with those runs, once per head (`State.reran`), and counts no round.
- While the attempts the job named are still the red ones, it waits up to `RERUN_WAIT` (15 minutes) after the job's delivery; then, or when the re-run failed again (a higher attempt), it gives `fix_checks` as before.
  Amended on 2027-01-01: it waits longer, at most `CHECKS_WAIT`, while the job is left to a session that took the place of the one that got it ([ADR-4700](4700-a-turn-that-hangs-a-job-nobody-takes-and-a-review-without-a-device.md) point 10).
- The rules of ADR-692 hold: a run still going is never re-run, a run at its third attempt is left failed, and a run held for Review 1 (`gate`) or a stale run is never re-run - a stale run would fail again in its first step, since a re-run keeps the event and its inputs.
  The hub's own `ci_rerun` therefore takes only the runs `rerun` names, never another red run beside them.
  Of these it takes only those at their first attempt, by `rerun` and by the webhook mirror alike (#4916).

### 3. Who carries out the re-run, and the gap

- The hub cannot re-run a run itself (section "Context"), so the job `rerun` is the cheapest bounded job of the session: its text names the runs, the session requests `github.rerun` for each, changes nothing, reads no logs and ends its turn (`agent_hub.coordinator.texts`).
- The trade-off: a flake (7 %) costs one short turn instead of a fix turn that reads logs and often pushes a needless new head, which then needs both reviews again; a real failure (45 %) costs one short turn more before its fix job.
- With D-1 the hub re-runs the run itself and the job `rerun` disappears; the decision of section 2 stays as it is.
  Amended by the addendum of #3056 to [ADR-1661](1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md): while `hub_pr_live` and `hub_pr_orchestration` are on and the organization has a writer, the hub alone re-runs the red runs of a head and the machine orders no `rerun`.
  It waits up to `RERUN_WAIT` for the hub's re-run in place of the job's delivery and then gives `fix_checks`; everywhere else the job `rerun` stays.
- The stale part of this ADR needs no write at all and saves its wake-ups in full.

### 4. The switch

- `coordinator_check_triage` in `src/agent_hub/features.json` switches the triage on or off per environment; it is read only by the coordinator, for a task in the mode (`agent_hub.coordinator.store.facts`).
- Off, the coordinator reads `red_checks` and `checks` as ADR-1417 does and orders no `rerun`; the build of `triage` stays, since it only reads.
- That build does not follow this switch: it runs for a task in the mode, and while the switch `hub_pr_orchestration` is on for every red pull request, whether or not a task leads it (section 1).

### 5. The measurement

The hub's own records count the model wake-ups per red check, for the measurement script of the phase-2 task (its item 7):

- Every state of the machine is kept: the current one in `hub.task_mode.driver_state` (mode `coordinator`) and every earlier one in `hub.row_history` (table `task_mode`, E-66).
- A job is `driver_state.order` with its `id`, `kind` and `head`; a delivered job has `delivered_at`, and the device audits its delivery `task.mode_driver {mode, step}`.
  Amended by ADR-1417's addendum "Every open pull request" (2026-12-21): a job of a pull request of the task besides its newest is `driver_state.others.<owner/name#number>.order`, and its delivery's audit row also names its `number`.
- Model wake-ups for red checks of a head: the distinct `order.id` of kind `fix_checks` (a fix turn) and of kind `rerun` (a short turn) with that `order.head` and a `delivered_at`.
- Failures of an older head the hub left out on a head: the highest `driver_state.stale` of the states with that `head`.
  Amended by ADR-1417's addendum "Every open pull request" (2026-12-21): the states include those under `driver_state.others`, each with its own `head` and `stale`.
- Re-runs that turned the head green: heads with a delivered `rerun` and no `fix_checks` after it.
- The comparison is per head with a red check, with the switch on against off, or against the states before this change.

## What stays as it is

- The CI rule (ADR-902, ADR-655), the re-run rules of ADR-692, the review rules (ADR-1153, ADR-1193), auto-merge (ADR-695, ADR-1276) and its facts are unchanged.
- No new rule, refusal or gate; no route of the hub changes (ADR-1191: the notices route only hands one more kind of job text).
- No device code changes, and the runner version stays (E-89): the job `rerun` reaches the session like every other job of the mode.

## Later

- The hub re-runs a red run itself once D-1 gives it a write credential; done by step 5 of ADR-1661, which its switch `hub_pr_live` turns on (section 3, amendment).

## Consequences

- A task in the mode with the switch on spends no model turn on a failure of an older head on its head.
- Plaintext at the hub: the number of left-out runs and the IDs and attempts of the runs to re-run, beside the facts auto-merge already keeps.
- One more read per failed check run of a coordinated head, and while the switch `hub_pr_orchestration` is on of the head of every red pull request, conditional with the reader's ETag (a `304` costs no budget), at most 10 per build.

## Alternatives considered

- **Telling a stale run by its duration or start time**: a run that fails within 45 seconds may also be a real failure, and the start time does not name the head the gate checked; the annotation names both commits.
- **Re-running through auto-merge's start of the CI gate with the merge account**: it runs only for a candidate that is no draft and in a class, and a new device order for the coordinator would add coordination to the device (E-88).
- **No re-run before D-1**: rejected, the owner ordered it; the switch lets the effect be measured.
