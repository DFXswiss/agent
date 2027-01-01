# ADR-1476: In the working mode `coordinator` Review 1 of a later round reviews the interdiff the hub names

Status: Proposed (2026-12-17, decision of the owner); builds on [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) and [ADR-1468](1468-carry-over-of-reviews-in-the-coordinator-mode.md); amends REVIEW.md ("What the review reports") and docs/a38.md ("Reduced review of a later head").

- [KONZEPT](../KONZEPT.md): [E-88](../KONZEPT.md#e-88), [E-76](../KONZEPT.md#e-76), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67)
- Deviates from DESIGN.md: no
- Summary: For a task in the working mode `coordinator`, from the second round on - an earlier head of the pull request has a clean Review 1 - the hub writes the scope of Review 1 of the new head: the interdiff since the last reviewed head, the touched files of the pull request and the earlier review comments with findings.
  The job `review_1` and its fixed prompt name the scope, so the Review 1 subagent reviews the interdiff and the touched files with the context they need, not the whole diff.
  The Review 1 comment still names the full head and counts as Review 1 of the head; its record carries one line `Scope: ...`.
  Review 2 stays a full review, except the reduced review of a conflict resolution ([ADR-3099](3099-the-review-of-a-conflict-resolution-reads-only-the-resolution.md)).
  Since 2026-12-27 this decision holds only where the reviews are review comments: while the review records decide, no Review 1 is scoped (ADR-3099, point 5).

(Numbered after its pull request, `adr/README.md`.)

## Owner decision of 2026-12-17

David May, an owner of this repository, decided on 2026-12-17 after the analysis of task #1654 was explained to him, in his words: "macht das alles sinn? falls ja dann go".
The decision, as the task's order states it: from round 2 on, Review 1 gets its scope from the hub - the interdiff since the last reviewed head, the touched files and the open findings - and Review 2 stays a full review.

## Context

- The measurement of task #1654 (30 days to 2026-12-16, DFXswiss/agent and DFXswiss/app): the interdiff of later rounds has a median of 124 lines against an own diff of 2,482 (about 6 %).
- 7 of the 19 blocking Review 2 findings on later heads lay outside the files of the interdiff: Review 2 therefore stays a full review, and only Review 1 is scoped.
- ADR-1417 version 1 runs Review 1 of every head over the whole diff; ADR-1193 already reduces it for a head that only merged the base or only changed Markdown (`agent a38 review-scope`).
- The hub keeps the A38 review comments per run and head (`hub.core_review`, ADR-1137) and reads GitHub with its own read-only App.

## Decision

### 1. The scope

- The option is the switch `coordinator_review1_scope` of `src/agent_hub/features.json`; it acts only for tasks with the working mode `coordinator`, in public and private repositories the hub's reader reads.
- The last reviewed head is the head of the newest clean Review 1 comment of the pull request's author on another head of the pull request (`agent_hub.coordinator.carry.candidates`).
- The hub computes the scope in its pull reader's pass, after the carry-over of ADR-1468, at most every 30 seconds and five tasks at a time (`agent_hub.coordinator.scope.judge_due`).
  Since 2026-12-31 a pass reads the driver states of at most 200 tasks (`carry.LOOKED`, [ADR-1468](1468-carry-over-of-reviews-in-the-coordinator-mode.md)), and the next pass goes on behind them.
- It reads three comparisons with its read-only App: the interdiff (`compare/{reviewed}...{head}`) and the own diff of each head against the base branch (`compare/{base}...{sha}`, which names its merge base).
- The touched files are the files of the interdiff that the pull request's own diff changes at the new head or changed at the reviewed head (a name or a former name of a rename), so a file the new head reverted to the base is touched too.
- What came in only with a merge of the moved base is no change of the pull request: the scope names both merge bases and leaves such files out, as ADR-1193 separates a merge of the base.
- The open findings are the review comments with defects on other heads since the reviewed Review 1, newest first, at most 20: a Review 2 that found defects, or a record a person posted.
- A Review 1 run posts only clean records; its findings went to the session in the review job and are fixed in the head the scope reviews.
- The scope is `full` - Review 1 reviews the whole diff as before - when a comparison may be cut (300 files, a further page) or is out of form, when more than 100 files are touched, or when a read failed; a transient failure records nothing, and the next pass reads again.
- A head that has its own Review 1 comment gets no scope.
- A head whose Review 1 the hub carried over (ADR-1468) is scoped as well: while the carried Review 1 counts, the scope is not used; when the head's light checks do not start and it gets its own Review 1 (`own_review1`), that job names the scope.

### 2. The record

- The scope is kept in the mode's driver state of the task (`hub.task_mode.driver_state`, `scope`): the outcome (`scoped`, `full`), the reviewed head and its Review 1 comment, the time, both merge bases, the touched paths, the changed lines of the interdiff in them and of the whole own diff, the comment IDs of the findings and the reason of a `full` scope.
- It is written only while the state is still at the new head, once; a new head starts without a scope.
  Repository and number must be those of the state too (amended on 2026-12-31), because two pull requests of a task can have the same head.
- The hub deletes nothing (E-66): the history of `hub.task_mode` keeps every earlier state with its scope.
- The hub keeps no code (E-67): paths, counts, SHAs and comment IDs only, and the comparisons are read without the ETag cache of the reader's client.

### 3. The job and the review

- A newly observed head waits at most 10 minutes for its scope, as for a carry-over judgement (`CARRY_WAIT`); without a scope by then, Review 1 reviews the whole diff.
- While the switch is on, the job `review_1` carries a `scoped` scope; its step 0 replaces the reduced review's start text of ADR-1193 (the hub's scope covers a merge-only head too).
- The fixed review prompt keeps every sentence REVIEW.md asks of a pass lane's prompt and adds the scope: the interdiff range with the full SHAs, the touched files, a moved merge base, the comments of the open findings, and the instruction to review the touched files with the context they need (callers, tests and the rules the changed lines touch) and the pull request text as always.
- The Review 1 comment names the full head in its block and its `Head` line and counts as Review 1 of the head, as always.
- Its record carries the line `Scope: interdiff <reviewed>..<head>, <n> touched files of the pull request (ADR-1476)` right after the `Runs` line; the A38 guard's parser and the hub's count such a comment (`tests/platform/hub/coordinator/test_scope.py`).
- Review 2 always reviews the whole diff, and its job is unchanged (amended on 2026-12-27 by [ADR-3099](3099-the-review-of-a-conflict-resolution-reads-only-the-resolution.md): except the reduced review of a conflict resolution).

### 4. What stays as it is

- Without the mode, with the switch off, on the first head and wherever the scope is `full`, Review 1 reviews the whole diff as today.
- Review 2, the merge rules of ADR-1153, the carry-over of ADR-1468 and the CI rule of ADR-902 are unchanged.
- No new rule, refusal or gate.

## Measurement

- The measure is the cost of Review 1 per later round, with and without the scope.
- The hub records per later head its scope in the driver state's history of `hub.task_mode` (`scope`: `outcome`, `interdiff_lines`, `own_lines`, the number of files, the reason of a `full` scope).
- On GitHub, a scoped Review 1 comment carries the line `Scope: interdiff ...` in its record, so the measurement script (`scripts/measure_pr_process.py` of #1470) can tell scoped from full Review 1 rounds from the pull requests alone and set them beside its interdiff/own-diff figure.
- The cost of one Review 1 run is the usage of the review session the job starts (`agent-platform` usage by session; its purpose names `Review 1 of <repo>#<number> at <head>`).
- The guard figure stays the share of final heads whose Review 2 found a defect (22 % in DFXswiss/agent, 9 % in DFXswiss/app over the 30 days to 2026-12-16): it must not rise.

## Consequences

- A later round's Review 1 reads about the interdiff instead of the whole diff; Review 2 keeps finding what lies outside it.
- Plaintext at the hub: paths, line counts, SHAs and comment IDs in the driver state, as ADR-1137 allows.
- The reader spends three REST reads per scoped head.

## Alternatives considered

- **A scoped Review 2 as well**: refused by the owner's decision; 7 of 19 blocking Review 2 findings lay outside the interdiff files.
- **Every file of the interdiff**: a merge of the moved base would put the base's own changes into the scope; ADR-1193 already separates them.
- **The scope in the session instead of the hub**: the session would compute what the hub can compute itself (E-76, E-88), and `agent a38 review-scope` needs a clone in a work VM.
