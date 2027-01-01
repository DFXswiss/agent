# ADR-1469: Coordinator mode - the hub prepares the base merge

Status: Proposed (2026-12-17); amends [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) §3 (step `conflict`) and §5 (job `conflict`).
Amended on 2026-12-21 by the owner's extension of D-1 of [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) to the process writes ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) section 6): the hub also writes the review comments, the label `ci` and the closing comment, and Ready with #1939.
`merge_base` and the resolution of a conflict stay with the session, because they write code: the statements below about the base merge hold as they are.
Amended on 2026-12-31 (#4680): a base merge without a conflict writes no code of its own, and for a finished pull request the hub makes it with GitHub's `update-branch` ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 4, "The base is taken in").
That holds in every working mode and needs neither this mode nor its switch; the resolution of a conflict and every base merge before a pull request is finished stay with the session.

- [KONZEPT](../KONZEPT.md): [E-88](../KONZEPT.md#e-88), [E-76](../KONZEPT.md#e-76), [E-67](../KONZEPT.md#e-67), [E-66](../KONZEPT.md#e-66), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: For a task in the working mode `coordinator` whose head GitHub reports as conflicting, the hub's reader lists the files both sides changed since the merge base, and the conflict job names them with the steps that avoid the refusals measured in 30 days.
  A merge the list predicts as clean gets a job without resolution and without tests.
  A clean merge without any model turn is not possible today, because the hub's only GitHub write credential is its merge executor's writer on DFX Agent's one App, which writes only merges (section "The gap").
  The option has its own switch, `coordinator_base_merge` in `src/agent_hub/features.json`.

(Numbered after its pull request, `adr/README.md`.)

## Owner decision of 2026-12-17

David May, an owner of this repository, decided on 2026-12-17, after the analysis of the pull-request lead time (task #1654) was explained to him, in his words: "macht das alles sinn? falls ja dann go".
That decision covers the evidence-based speed-ups of the coordinator mode, among them this one: the hub prepares the base merge, so that only a real conflict needs the model.

## Context

- Evidence of 30 days up to 2026-12-16 (task #1654): 48 % of the later heads of a pull request in DFXswiss/agent contain a base merge.
- The platform's operations of this workgroup, 30 days up to 2026-12-17 (`list_workgroup_operations`, type `github.merge_base`): 4,045 succeeded and 1,309 did not.
  The largest codes are `upstream_error` 530 (511 refused, 19 failed), `merge_unsupported` 477, `workspace_dirty` 123 and `timeout` 90.
- `upstream_error` was an incident, no property of the operation: 492 of the 511 refusals fell between 2026-12-10 and 2026-12-14 10:00 UTC, and none came since (1,139 succeeded since).
  The coordinator cannot avoid such a failure; the operation names the failed request since then (`agent_runner.github.merge_base`, `request_failed`).
- Since 2026-12-14 10:00 UTC the refusals are `merge_unsupported` 38 (a head in a fork the task does not write, often called again several times in the same task) and `workspace_dirty` 23.
- The merge commits that followed a preparation were refused 642 times in the same 30 days (`github.commit`): `conflicts_unresolved` 439 (a merged file changed without a decision, or a conflict left), `merge_outdated` 82, `conflict_markers` 73 and `merge_pending` 48.
- The job `conflict` of ADR-1417 tells the session to call `github.merge_base`, resolve and commit; it names neither the files nor these refusals.
- The hub keeps GitHub's conflict state of each pull request with the head it was computed for (`hub.core_pull.mergeable`, `mergeable_head_sha`, `mergeable_current`, ADR-1137), and the coordinator already acts only on a conflict that is current for the head.
- The hub reads the core repositories with a read-only GitHub App and builds auto-merge's facts of the coordinator's pull requests (`agent_hub.automerge.hubfacts`, ADR-1316 P5).

## Decision

### 1. The hub reads the files of both sides

- For a due pull request of a task in the mode whose current head GitHub reports as conflicting (`hubfacts._CONFLICTED`), the reader's build of the facts also reads two comparisons with the read-only App: the head's side (`GET /repos/{r}/compare/{base}...{head}`) and the base's side (`GET /repos/{r}/compare/{head}...{base}`) since their merge base (`agent_hub.coordinator.basemerge.overlap`).
- The files both lists name, with the old path of a rename, are the files both sides changed; every conflict of the merge is among them.
- The list is kept with the facts of the head under `conflict_paths` (`hub.core_pull_facts.facts`): at most 100 paths in their order and the count of all.
  Auto-merge decides nothing on it, and the facts of its parity with the device are built without it.
- A list GitHub may have cut (300 files or more) or one that does not read leaves the list unknown; a failure of the budget holds the reader's pass as every other read of the build does.
- Paths and a count are no copy of code (E-67); the hub deletes nothing, the row's history keeps every earlier build (E-66).
- The reads run on the reader's loop and budget, in the background; no route of the hub changes, so rule E-87 has no new call to measure.

### 2. The machine waits briefly for the list

- In the step `conflict` (ADR-1417 §3), while the facts of the conflicting head are not built yet, the machine waits in `conflict` without a job, at most `PREPARE_WAIT` (10 minutes, a constant of this version), then gives the job without the list.
- The list of the fresh facts of exactly the head goes into the job (`Order.paths`, `Order.overlap`); a job already given is not given again for the same head.

### 3. The job names the files and the steps that avoid the refusals

- With a list, the job names the files (at most 30, and the count of all) and says that the conflicts are among them and no other file needs a decision.
- With an empty list, the job says that the merge is expected to be clean: when `github.merge_base` lists no conflict, the session changes nothing, runs no tests, commits with `merge: true` and pushes at once.
- Both forms name the measured refusals and what to do:
  - `workspace_dirty`: commit and push the change's own files, and replace them only with the person's agreement;
    for any other files a new subagent with an empty workspace does the merge at once ([ADR-1088](1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md), amendment of 2026-12-27);
  - `merge_unsupported`: one `github.rebase` of the task's own fork branch, never another `github.merge_base` for the head;
  - `conflicts_unresolved`: a merged file changed on purpose needs a decision `edited`;
  - `merge_pending`: the merge commit comes first;
  - `merge_outdated`: prepare the merge again;
  - `conflict_markers`: remove every marker.
- Without a list (the switch off, a list that does not read, or the wait over) the job is that of ADR-1417 unchanged.
- Every form says that the session merges itself, pushes the merge before any test and tests after the push ([ADR-1088](1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md), amendment of 2026-12-27).

### 4. The switch

- `coordinator_base_merge` of `src/agent_hub/features.json` switches the option per environment with one line.
- It acts only for tasks in the mode; off, the reader reads nothing of it, the machine waits for nothing and the job is that of ADR-1417.
- Without the mode every task works exactly as today.

### 5. The measurement

Item 7 of the coordinator's phase 2 counts the effect from the hub's own records, per conflicting head of a task in the mode:

- the conflict jobs: the history of the mode's row (`hub.row_history` of `hub.task_mode`, and the row itself), whose `driver_state->'order'` has the `kind` `conflict`, one per job ID;
  amended by ADR-1417's addendum "Every open pull request" (2026-12-21): also the `order` of each state under `driver_state->'others'` (a pull request of the task besides its newest);
- per conflict job: `paths` (a list was given) and `overlap` (its count; 0 is a predicted clean merge);
- the model turns per conflict: the conflict jobs of the same head plus the `ask` jobs that followed them;
- the failed preparations per job: `hub.operation` of the task with `type` `github.merge_base`, `created_at` between the job's `delivered_at` and the next head's step `observe`, by `state` and `error_code`;
- the refused merge commits per job: `hub.operation` with `type` `github.commit` in the same window and `error_code` in `conflicts_unresolved`, `merge_outdated`, `merge_pending`, `conflict_markers`;
- the comparison: the same counts of conflict jobs without a list (the switch off, or before this change).

How often GitHub's conflict was stale or a merge was clean the hub cannot count today: the result of `github.merge_base` (its `conflicts_total`) is sealed in the operation's result event.
An empty list in a job is the hub's own prediction of a clean merge; the next head after such a job, reached in one turn without a refused commit, is the measured clean case.

## The gap: no clean merge without the model

- A merge that turns out clean still needs one short turn of the session: `github.merge_base`, `github.commit` with `merge: true`, `github.push`.
- The hub cannot make it itself: its only GitHub write credential is its merge executor's writer on DFX Agent's one App, which writes only merges (ADR-1660; D-1 of ADR-1316 is open for any other write), and it cannot start an operation of a session without the model.
- GitHub's `PUT /repos/{r}/pulls/{n}/update-branch` with `expected_head_sha` would merge a clean base into the head with a merge commit GitHub signs, but only with a write credential.
- Carrying it out as a new order of a device with the merge account is no way either: it would add GitHub coordination to `src/agent_runner`, which rule E-88 forbids.
- With D-1 the hub calls `update-branch` itself for a head whose list is empty, and gives the job only when GitHub refuses it (a real conflict).

## Consequences

- A conflict job of a task in the mode names its files and the known refusals, so the session needs fewer failed calls and refused commits per conflict; a predicted clean merge takes one short turn without resolution and tests.
- The reader spends two more conditional reads per build of a conflicting head of a task in the mode, only while the switch is on.
- Plaintext at the hub: the paths both sides changed and their count, for the core repositories whose pull requests the hub already keeps in the clear (ADR-1137).

## Alternatives considered

- **The hub merges a clean base itself (`update-branch`)**: needs a write credential (D-1); see "The gap".
- **A device order with the merge account**: coordination on the device, refused by E-88.
- **The list from the session's own `github.merge_base`**: its result is sealed for the hub, and the session already reads it; the hub's list serves before the call and for the measurement.
- **A table of its own for the list**: a migration for a value that belongs to the facts of one head; the facts row has its history already.
