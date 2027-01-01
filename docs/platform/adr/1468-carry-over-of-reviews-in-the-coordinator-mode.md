# ADR-1468: In the working mode `coordinator` the hub carries Review 1 and Review 2 over a head whose own diff did not change

Status: Proposed (2026-12-17, decision of the owner); amends [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) decision 1 and the [ADR-1193](1193-reduced-review-of-merge-only-and-markdown-only-heads.md) addendum of 2026-12-15; builds on [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md).
Amended on 2026-12-21 by the owner's extension of D-1 of [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) to the process writes ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) section 6): the hub now writes the coordinator's review comments, the label `ci` and the closing comment on DFX Agent's App, and Ready with #1939.
A carry-over record is not among these writes: the hub posts only the record of a review run of the head itself, so the follow-up and the alternative below that name D-1 stand for that reason.
Status of 2026-12-21 ([ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md), WP-29c): the runner's pre-check of `github.merge` judges no A38 reviews any more; the hub's merge executor judges them and refuses a carried head with its own reason (`review1`, `review2`).
The device code `review_rule=review_head_mismatch` of section 6 remains only for the device's auto-merge attempt until #1938 (WP-29a) and for runners of version 6 or of version 7 before WP-29c.
Amended on 2026-12-24 by the owner's decision on #2429: while the switch `records_decide` is on, the candidates and the judgement come from the review records of the older head and their clear facts, and only a judgement of that source counts ([pull request records](../pull-request-records.md), "With the record deciding").
A comment from before the activation is never carried, and after the way back a judgement that names a record counts no more.
The coordinator counts a carried judgement as before, and section 6 is unchanged: auto-merge and `github.merge` count only a review of exactly the head, so the job of a closing the hub keeps as a record says that a person merges a carried head; the closing comment on GitHub does not (#3317).
Since [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md) (2026-12-26) the hub carries the review records themselves over to a head that only takes the base branch in, for every task and also for the merge; this carry stays for the working mode beside it.
Since 2026-12-27 that holds too when the merge conflicted in nothing but Markdown and CSV files, and at a head whose own commits change nothing but CSV files ([ADR-3588](3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md)).
Amended on 2026-12-29: a head that changes no file against its base is judged `changed`, whatever its tree, because nothing of what was reviewed is left.
No carry kept earlier counts for such a head either.
Amended on 2026-12-31: while the switch `records_decide` is on, this carry judges nothing and counts for no open head; a review stays valid then by the review record of ADR-2930 or the visual baseline carry of ADR-1525 ([amendment below](#amendment-2026-12-31-one-carry-while-the-records-decide)).
Where the lines of 2026-12-24 and of ADR-2930 above say otherwise, this one holds.

- [KONZEPT](../KONZEPT.md): [E-88](../KONZEPT.md#e-88), [E-76](../KONZEPT.md#e-76), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67)
- Deviates from DESIGN.md: no
- Summary: For a task in the working mode `coordinator`, the hub proves with its read-only App whether a new head has the same own diff as the head of the last clean Review 1 or Review 2: the same tree on the same merge base, or the same patch-id of the own diff against the merge base after a base move.
  It records the judgement with its evidence, and a carried review counts as the review of the new head: the coordinator gives no review job for it, and a merge obligation of ADR-1153 counts it.
  The checks still run on the new head; a private repository, whose full suite needs a Review 1 comment of the head, carries nothing.
  A head whose conflict resolution changed the own diff keeps today's reduced review (ADR-1193).

(Numbered after its pull request, `adr/README.md`.)

## Owner decision of 2026-12-17

David May, an owner of this repository, decided on 2026-12-17 after the analysis of task #1654 was explained to him, in his words: "macht das alles sinn? falls ja dann go".
The decision, as the task's order states it:

- ADR-1153 amended: a carry-over record written by the hub counts as Review 1 / Review 2 for a new head when the hub proves the task's own diff did not change (identical tree, or identical `git patch-id --stable` of the own diff against the merge base after a base move, or message-only change).
- The record names the new head and carries the evidence (old reviewed head, tree / patch-id).
- The full suite still runs on the new head.
- Heads whose conflict resolution changed the own diff keep today's reduced review (ADR-1193).
- The ADR-1193 addendum ("Review 2 names exactly the merged head") is adjusted accordingly.
- Not adopted: Review 1 and Review 2 in parallel, and "LGTM with comments"; ADR-1153 stays strict otherwise.

## Context

- The measurement of task #1654 (30 days to 2026-12-16, DFXswiss/agent and DFXswiss/app): 7 % of the later heads (148 of 2,044) had an unchanged own diff, 43 with the same tree and 105 with the same patch-id.
- Only 10 of those 148 heads got any finding, and their reviews cost some 250 model review runs, 1,000 USD and 44 hours of waiting per 30 days.
- ADR-1417 version 1 runs both reviews again on every new head, as today's process does.
- The hub keeps the A38 review comments per run and head (`hub.core_review`, ADR-1137) and reads GitHub with its own read-only App.

## Decision

### 1. The judgement

- The option is the switch `coordinator_review_carry` of `src/agent_hub/features.json`; it acts only for tasks with the working mode `coordinator` whose pull request is in a public repository the hub's reader reads.
- Candidates (`agent_hub.coordinator.carry.candidates`): per review run, the newest A38 review comment of the pull request's author on another head of the pull request; a run whose newest comment reports no defect may carry over.
- A run that has a review comment of the head itself needs no judgement: the comment of the head always wins.
- The hub judges in its pull reader's pass, on the reader's loop and rate budget, at most every 30 seconds and five tasks at a time (`judge_due`).
- The comparison of each head with the base branch (`GET /repos/{repo}/compare/{base}...{sha}`) names its merge base and its own diff, the diff from the merge base to the head.
- The same tree of both heads (`GET /repos/{repo}/git/commits/{sha}`) on the same merge base - a message-only change, or a head that changes nothing - is `carried` with the evidence `tree`.
- The same tree on another merge base proves nothing by itself: a merge of the moved base whose conflict was resolved by keeping the own side keeps the tree and changes the own diff (it now reverts the base's change).
- Else the same patch-id of the two own diffs is `carried` with the evidence `patch_id`, another one `changed`.
- The patch-id is `git patch-id --stable --verbatim` on GitHub's patches: hunks without their line numbers, every line with its whitespace, files in the order of their names, hashed with SHA-256 together with each file's status and names.
- It keeps the whitespace that the default `git patch-id` drops, because an indentation can change what code does: stricter than the owner's `--stable`, so it carries fewer heads, never a head with another meaning.
- A base change inside a hunk's context changes the patch-id, so such a head is not carried.
- A comparison that may be cut (300 files, a further page) or a file without a patch (binary, too large, a mode change) proves no patch-id: `unproven`, unless the same tree on the same merge base proves the head.
- Review 2 carries over only when its comment's block names the older head with the integer defects 0 and, where the approval policy names the model of Review 2 for the base, that model on every pass lane (ADR-1153 decision 3); else `unproven`.
- A read the budget holds ends the pass, a transient failure records nothing (the next pass reads again), any other failure is `unproven`.

### 2. The record

- The judgement of each run is kept in the mode's driver state of the task (`hub.task_mode.driver_state`, `carry`): the run, the outcome (`carried`, `changed`, `unproven`), the older head, the comment carried, the time, the evidence (`tree` or `patch_id`) and its value.
- The driver state names the new head; a judgement is written only while the state is still at that head, once per run.
- A new head starts with no judgement.
- The hub deletes nothing (E-66): the history of `hub.task_mode` keeps every earlier state with its judgements.
- The hub keeps no code (E-67): tree SHAs, patch-ids, head SHAs and comment IDs only.
- A comparison is read without the ETag cache of the reader's client (`GitHubApp.rest` with `keep` false), so its patches leave the process with the judgement.
- No migration: the driver state exists for the mode's state (ADR-1417 section 2).

### 3. Where a carried review counts

- The coordinator's machine (`agent_hub.coordinator.machine`): while the switch is on, a run without a review comment of the head counts the judgement `carried` as its review, so it gives no review job for it.
- With the switch off the machine counts no judgement, also one recorded while it was on: switching it off stops every carry of an open head at once.
- A newly observed head waits at most 10 minutes (`CARRY_WAIT`) for the judgement while an older clean review could carry over and the hub's reader reads the repository; where it does not read (throttled, a read error), no judgement can come and the head does not wait.
- Review 2's job names a carried Review 1 with its older head, and the closing comment names every carried A38 record with its head (`texts.CARRIED_LINE`).
- The merge obligation of ADR-1153 decision 4 (`agent_hub.tasks.obligations.carried`): a word `missing` or `stale` of a carried run becomes `ok` (Review 1) or `clean` (Review 2) in the facts of the hub and of the device before they open or change an obligation.
- The words a device reported are kept as read (`hub.merge_review`).
- A record the hub wrote while the switch was on keeps counting for the merge obligation of the head it names, whatever the switch says later: the head was reviewed under that record when it was merged.

### 4. The light checks and the full suite

- The light checks of ADR-902 start on a Review 1 comment of the head; a carried Review 1 is no comment of the head and starts nothing.
- The machine therefore keeps a carried Review 1 only while the light checks of the head have a run, or for 15 minutes (`LIGHT_WAIT`) after the judgement.
- After that the head gets its own Review 1 (`own_review1`), whose comment starts its light checks as today.
- The light checks on push of the mode (item 5 of the same owner order, the ADR-902 amendment for the mode) make the carried Review 1 hold without that fallback.
  Since the amendment of 2026-12-24 to [ADR-1478](1478-coordinator-light-checks-on-push.md) that start is no exception any more and runs only while the switch `coordinator_light_on_push` is on; while it is off, the fallback above applies.
- After a carried Review 1, Review 2's job names no label: before a Review 1 comment of the head only a person adds `ci` (ADR-983), and the label would start nothing without that comment.
- A private repository carries nothing: its full suite and local CI report (ADR-655) start only after a Review 1 comment of the head (`agent a38 run` is held until then, and the guard refuses a report without it), so such a head keeps today's two review runs, and the full suite runs on it as before.
- In a public repository the checks of the head on GitHub are the suite, and they run on the new head as for every head.
- The closing job still comes only when every check of the head passed.

### 5. What stays as it is

- Without the mode, or with the switch off, the hub judges nothing and the machine counts no judgement, so every head is reviewed as today; only the merge obligation of a head merged under a record written while the switch was on counts that record (section 3).
- A head whose own diff changed - also by a conflict resolution - keeps today's process, and a `merge` or `markdown` head the reduced review of ADR-1193.
- No new rule, refusal or gate.

### 6. What does not count a carried review yet (gaps)

- `github.merge`, the device's re-check of auto-merge right before the merge call (`agent_runner.github.automerge.merge_checks`), the Ready rule of ADR-1298 and the approval gate `agent/approval` read only the A38 review comments on GitHub, with the guard's protected parser (`agent_cli.a38_review`).
- They run on a device and cannot read the hub's record: a device route or an order field for it is new device work under E-88 and E-89 (a new route on the inventory, a raised runner version), which this change does not build.
- Auto-merge's hub facts are left strict as well, so the hub orders no merge its device would refuse.
- Status of 2026-12-21 (WP-29a, RG-04): the device's re-check of auto-merge (`automerge.merge_checks`) named in the first point is removed with the device's merge, so that point reads since then for `github.merge`, the Ready rule and the approval gate only.
  The hub's merge executor merges instead, and auto-merge's hub facts still count no carried review: the hub hands its executor no merge of a carried head, where the point above says "orders no merge its device would refuse".
- Consequence: a carried head is not merged by auto-merge, and `github.merge` refuses it with `review_rule=review_head_mismatch`; a person who merges it on GitHub owes no review, because the merge obligation counts the record.
- In DFXswiss/agent the gate does not judge yet and almost every pull request is merged by a person, so the saving holds there.
- Private repositories carry nothing (section 4): their full suite needs a Review 1 comment of the head, which a record is not.
- The follow-up: the hub names the carried runs to the device with its merge order and the device's review rule counts the named older comment after it verified that comment with the guard's parser; or the hub writes the record on GitHub once a decision adds a carry-over record to its writes (D-1 of ADR-1316, extended on 2026-12-21 to the records of review runs of the head only).

## Measurement

- The share of carried heads, for the measurement script of item 7 of the owner's order: per new head of a task with the mode, the judgements in the driver state's history of `hub.task_mode` (`row_history` of the table, the column `driver_state`, its key `carry`) - heads with a run `carried` over heads judged.
  Amended by ADR-1417's addendum "Every open pull request" (2026-12-21): a judgement is written for the task's newest pull request only, and stays with its state when that state moves under `driver_state->'others'`, where the key `carry` of each kept state counts the same way, once per head.
- The same heads are visible on GitHub: the closing comment of a carried head carries the line `- Carried over: the A38 record <comment> of head <sha>, whose own diff the hub proved unchanged (ADR-1468)`.
- The guard figure: the share of final heads whose Review 2 found a defect (22 % in DFXswiss/agent, 9 % in DFXswiss/app over the 30 days to 2026-12-16) must not rise.
- The expected saving: some 250 review runs, 1,000 USD and 44 hours of waiting per 30 days at today's volume.

## Consequences

- A task in the mode spends no review run on a head whose own diff did not change, once its light checks start without a Review 1 comment.
- Plaintext at the hub: tree SHAs, patch-ids, head SHAs and comment IDs in the driver state, as ADR-1137 allows.
- The reader spends a few REST reads per judged head (two commits, at most two comparisons and one comment).

## Alternatives considered

- **A table of its own for the records**: the driver state already keeps the head's state with its history; a table would add a migration and nothing the measurement needs.
- **Blob SHAs of the changed files instead of patches**: the head's blobs alone do not prove the own diff unchanged after a base move inside a changed file, and the base's blobs need further reads; the patch-id is the owner's evidence.
- **A carry-over comment on GitHub**: the hub's writes of D-1 (extended on 2026-12-21) hold no carry-over record, and a session posting an A38 record of a review it did not run would misstate who reviewed the head.

## Amendment (2026-12-26): a head whose conflict resolution changed the own diff

While the review records decide, "today's reduced review" of such a head is the one of [ADR-3099](3099-the-review-of-a-conflict-resolution-reads-only-the-resolution.md): Review 1 and Review 2 each read the conflict resolution and give a record of the new head.
The carry-over itself does not change.

## Amendment (2026-12-31): one carry while the records decide

Two rules carried a review to a new head in this mode: this one, a judgement in the driver state, and [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md), a review record of the new head.
A head only this one accepted got no light checks, because they start on a record, and after 15 minutes a new Review 1.
A Review 2 it carried counted for the coordinator and was missing for auto-merge and `github.merge`.

- While `records_decide` is on, the reader's pass of this carry judges nothing (`carry.judge_due`), and the machine counts no judgement for an open head, also none kept before (`machine.Facts.carry_on` is false).
- A review counts for a later head by the record ADR-2930 writes, which the coordinator, the light checks, Ready, auto-merge and the merge all read as a review of that head.
- The one other carry is that of [ADR-1525](1525-visual-review-of-screenshot-baselines-keeps-the-code-reviews.md): a head that changes only approved screenshot baselines keeps the clean reviews of the reviewed head until a later rejection withdraws the approval.
  Ready, auto-merge and the merge read it from the review columns, and the coordinator reads the same rule (`agent_hub.automerge.review_columns.CARRIED_REVIEWS`, `store.review_rows`).
  The CI controller does not: it starts the light checks only on a review record of exactly the head.
  So the coordinator counts such a Review 1 only once the light checks of the head have a run, and orders a Review 1 of the head before.
- A build of the facts that could not read the workflow runs keeps `light_missing` false as well (`hubfacts.LIGHT_UNREAD`), and the carried Review 1 counts until the next build.
  That time is harmless: such a build names the checks `failure` and never `success`, so the head only waits in the step `checks`: no job `closing` and no Review 2 comes from it, and Ready, auto-merge and the merge hold.
  This also holds where only Review 1 is carried and the rows of the heavy runs are green (`machine.Facts.light_unread`): Review 2 waits until a build read the light checks.
  Such checks do not count as held, so the question after 15 minutes of held checks does not come; the limit of the step `checks` stays.
  Only a check that is red gives its job then, as at every head.
  The next build is due after 5 minutes (`hubfacts.REBUILD_S`); once it reads that no light check ran, the coordinator orders the Review 1 of the head.
  Not counting it would order a full Review 1 for every failed read of GitHub.
- A later build of the same head that fails hides no carried review from the coordinator: the facts of the head's last build that worked still stand in the row, and a newer visual record still withdraws them at once.
  The review columns, and so every merge, count no carry beside a failed build.
- A clean Review 2 of the head itself hides the carried one only when its model counts (`store.counted_reviews`), as in the review columns.
  One with a merge blocker, or whose model the hub has not read yet, leaves the head without a Review 2.
- For a head that keeps the same own diff but does more than ADR-2930 allows, such as a rebase or a changed commit message, the 15 minutes of `LIGHT_WAIT` are gone.
- Two more cases lose the carry, because ADR-2930 compares neither: a pull request into another branch than the repository's working branch, and a run whose other run has an open merge blocker in its newest record.
- No head counts as reviewed for the merge that did not before.
- The merge obligation of ADR-1153 needs no judgement for a record ADR-2930 wrote, because the hub's review state and the device's facts both read it as the review of the merged head.
- A judgement kept before this amendment keeps counting for the merge obligation of the head it names (section 3), and the hub deletes none (E-66).
- While `records_decide` is off, the comments decide and this carry works as sections 1 to 6 say.
  A judgement that names a record takes no place then: the run is judged again by its comment, and both judgements are kept.
- A judgement is kept only for the pull request it was made for: its repository, number and head must be those of the driver state, because two pull requests of a task can have the same head.
  The same holds for the scope of a later Review 1 ([ADR-1476](1476-scoped-review-1-of-a-later-round-in-the-coordinator-mode.md), `scope.keep`).
- A pass of the judgements reads the driver states of at most 200 tasks (`carry.LOOKED`) and the next pass goes on behind them.
  Before, a pass went through every task in the mode when all of them were judged, so its cost grew with their number ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)).
  The scope of a later Review 1 (`scope.due`) has the same bound.
- The switch `coordinator_review_carry` keeps its name and its value.
