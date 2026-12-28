# ADR-1478: In the working mode coordinator the light checks start on push, in parallel with Review 1

Status: Proposed (2026-12-17); amends [ADR-902](902-no-ci-before-review-1.md) narrowly, [ADR-1259](1259-sessions-start-allowed-workflows.md) (the allowlist gains the light checks, check H4c the fact `light`) and [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) §3 and §5.
Amended on 2026-12-21 by the owner's extension of D-1 of [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) to the process writes ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) section 6): the hub also writes the review comments, the label `ci` and the closing comment, and Ready with #1939.
The dispatch of the light checks is not among them: the statements below that the session starts them hold as they are.
Amended on 2026-12-24 (section "Amendment of 2026-12-24: the light checks start only after Review 1"): the start on push is no exception to ADR-902 any more; the summary and sections 1 and 2 describe what runs only while the switch `coordinator_light_on_push` is on.

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59), [E-76](../KONZEPT.md#e-76), [E-88](../KONZEPT.md#e-88), [E-89](../KONZEPT.md#e-89)
- Deviates from DESIGN.md: no
- Summary: For a task in the working mode `coordinator` the light checks of its own pull request's branch start on push, in parallel with Review 1, instead of after the Review 1 comment.
  A light check that goes red before Review 2 ends the hub's wait for the reviews and goes into the fix job.
  Behind the switch `coordinator_light_on_push` (`src/agent_hub/features.json`); every other task, and every pull request from a fork, keeps ADR-902 unchanged, and heavy suites stay after Review 1 (ADR-655).

(Numbered after its pull request, `adr/README.md`.)

## Owner decision of 2026-12-17

David May, an owner of this repository, decided on 2026-12-17, after the analysis of task #1654 was explained to him, in the owner's words: "macht das alles sinn? falls ja dann go".
The decision text for this ADR, one sentence per line:

- "ADR-902 loosened, narrowly: light checks run on push, in parallel with Review 1, only for tasks in the mode coordinator and only for the task's own branches (no forks of strangers)."
- "When a light check goes red, the hub stops the running Review 1 and bundles the failure into the fix job."
- "Heavy suites stay after Review 1 (ADR-655)."

## Context

- The evidence of task #1654 (30 days to 2026-12-16): about 490 rounds in which a light check went red after Review 1 had passed, each a Review 1 spent on a head that a fix then replaced.
- ADR-902 starts no run that takes a runner before a Review 1 comment names the head; the CI gate `ci after review 1` checks that comment and dispatches the light workflows for exactly that head.
- The gate's script is pinned by its SHA-256 (`tests/platform/test_ci_start_rule.py`) and starts nothing without the comment.
- The hub's only GitHub write credential is its merge executor's writer on DFX Agent's one App, which writes only merges (ADR-1660; D-1 of ADR-1316 is open for any other write), and the only device orders with a write account are auto-merge's start of the gate and its Ready, which E-88 does not let grow.
- The light workflows themselves start on `workflow_dispatch` with the input `head` and fail in their first step when it is not the branch's tip.
- A session already starts workflows of its own pull request's branch through the operation `github.workflow_dispatch` (ADR-1259): only pairs of the allowlist in its contract, only the head branch of an open pull request of the task in the repository itself (never a fork's branch: check H4c of the hub), only for a workflow file the branch did not change, and held to the checked head.
  That is a file the default branch held as its own state: a workflow the branch itself changed or added is refused, and one develop changed after the branch left it refuses no light check (ADR-1259 amendment of 2026-12-21).

## Decision

### 1. Who starts the light runs: the session, with the existing operation

- The light checks of the CI gate are pairs of the allowlist of `github.workflow_dispatch`, marked as such in `$defs/light` of `contracts/workflow-dispatch.json`: `DFXswiss/agent` with `platform-pr-check.yml` and `platform-static.yml`, `DFXswiss/app` with `pr.yml`.
- The registering device reads from the contract whether a request names such a pair and names it to the hub as the fact `light` (`dispatch_pull.light`, `agent_runner.operations.contract.light`); it refuses nothing by it (E-76).
- The hub's check H4c (`agent_hub.operations.dispatch`) admits a light dispatch only while the switch `coordinator_light_on_push` is on and the task has the working mode `coordinator` on.
- Every other light dispatch is refused `rights_denied` with the reason `light_not_coordinated`, after the fact `workflow` and before the tags, and the session reads why.
- A repetition of the registration answers the same reason, although the hub keeps only the code: while a light check may not start for the task, `light_not_coordinated`; once it may, a tag of the task that matches then says the light rule refused it (the tags come after it), and none says `not_own` (`dispatch.replayed_refusal`, one more probe of the links only in that case).
- Fork safety stays as ADR-1259 built it: the hub admits only the head branch of an open pull request of the task in the repository itself, a fork's branch is never one, and a workflow file the branch changed is refused.
- The run is held to the checked head, and the light workflow's own first step checks the head against the branch's tip.
- The coordinator does not cost a turn for it: the first job `review_1` of a head names the dispatches (`agent_hub.coordinator.texts`, step 0a), so the session starts them right before it starts the review subagent.
- The hub names them from its copy of `$defs/light` (`agent_hub.coordinator.light`, kept equal by a test), the head branch and the inputs the gate of the repository passes.
- In `DFXswiss/agent` these are `pr` and `head` for `platform-pr-check.yml` and `platform-static.yml`; in `DFXswiss/app` `pr`, `head` and `base` (the pull request's base branch) for `pr.yml`, which without `base` would run the whole Jest suite instead of the tests the change touches (`light.WITH_BASE`).
- It names them only while the switch is on and the hub's last build of the pull request's facts says the head is no fork's.
- The first head of a pull request without such a build gets no dispatch and keeps ADR-902.
- Amended on 2026-12-23 (the two lines above): the hub names them while the switch is on unless that build says the head is a fork's; without a build, or one that does not tell, it names them too.
  In the evidence run of #2149 the first head's first `review_1` job, the head's only one that names them, came before auto-merge built any facts of the new pull request, so the head got no light checks.
  Check H4c still admits only the head branch of the task's own pull request in the repository itself, so a dispatch named for a fork's branch is refused there and starts nothing ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum of 2026-12-23).
- Every later `review_1` job of the same head names none, also one after a fix job that ended Review 1 (`State.lit`).

### 2. A red light check before Review 2

- The machine decides on the checks of the head as before (ADR-1417 §3, with the triage of ADR-1467 where it is on).
- While the switch gives the head light checks, a red check of the head before Review 2 ends the wait for the reviews: the job `rerun` of ADR-1467 where it applies, else `fix_checks`.
- While Review 1 has no record yet, the fix job names run 1, and its text tells the session to end its review subagent with `subagent.stop` and post nothing of its result.
- When Review 1 of the head found defects, the same fix job names its review comment as well, so one push fixes the findings and the failed check (the bundling of the owner's decision).
- The job `rerun`, and a fix job without run 1, leave a running review as it is: once the re-run shows or the session ends its turn without a new head, the machine waits for that review's result again with its tries and from the start of its wait, so an invalid record posted meanwhile starts the run again at once, and it never orders the same run a second time (`State.running`).
- The job `rerun` names such a review: its session lets the review run to its end - a clean review posts its comment itself, and the session fixes and pushes the findings of one with defects as the review job says - and changes nothing else.
  Amended on 2026-12-23: a review subagent that answers with its comment (Review 1, and Review 2 where the central policy governs it) has that comment posted unchanged by the session (`texts.REVIEWING_STEP`).
- The re-run's wait of ADR-1467 counts from the delivery of the job `rerun`, also after the machine went back to the wait for such a review, and an invalid record of either review counts as none.
- The hub cannot stop a session's subagent: a review that the session does not end runs to its end and reviews a head that the fix replaces; its record names that head and counts for nothing on the new one.
- A Review 1 that passed before the light check went red is not repeated for that head: the fix makes a new head, which gets both reviews again as today.

### 3. The gate after Review 1

- Heavy suites start only after Review 1, by hand (ADR-655, ADR-863).
- The gate itself always waits for Review 1 and never dispatches a fork's branch (ADR-902).
- After Review 1 the gate starts only the missing light workflows (ADR-902, default CI budget).
  It reuses a dispatch for the same repository, workflow and branch when both the requested and actual commit match the head, even if that run is still going.
  An incomplete dispatch history fails the gate.
  On DFXswiss/agent a failed check goes to `fix_checks` and any retry of the same head is manual (ADR-1467 section 2).
- A pull request that changes a light workflow file has it dispatched by the gate only, after Review 1: the operation refuses a workflow file the branch changed (ADR-1259).

### 4. Releases and versions

- The guest refuses a pair it does not hold in its bundled contracts, and the runner one its byte copy does not hold; a light dispatch works once the release and the golden that hold this change run.
- An older runner never dispatches a light check (its contract lacks the pair), so the hub needs nothing an older runner would have to carry out, and the runner version stays (E-89).
- A runner that runs before its hub sends `light` to a hub that does not take it, and that registration is refused; the release order of `docs/platform/runbooks/platform-release.md` (runners first) makes that a short window that only light dispatches meet.

### 5. The measurement

The hub's own records count what the measurement script of the phase-2 task reads (#1470):

- Every state of the machine: the current one in `hub.task_mode.driver_state` (mode `coordinator`) and every earlier one in `hub.row_history` (table `task_mode`).
- A light check caught in parallel with Review 1: a delivered job of kind `fix_checks` with `run` 1 for its `order.head`.
- A light failure after Review 1 (the figure of the evidence): a delivered job of kind `fix_checks` without `run` for a head that has a clean Review 1 record in `hub.core_review`.
- A light failure bundled with the findings of Review 1: a delivered job of kind `fix_checks` with a `comment_id`.
- Heads that started their light checks on push: a delivered `review_1` job whose `order.light` is not empty; the dispatches themselves are operations `github.workflow_dispatch` of the task (`hub.operation`, audit `operation.*`).
- Light dispatches refused for a task without the mode: audit `operation.rejected` of type `github.workflow_dispatch` with `rights_denied`.
- The comparison is per head, with the switch on against off.

## Amendment of 2026-12-24: the light checks start only after Review 1

- On a feature pull request into `develop` the light checks start automatically only once Review 1 of the head has no defect, also for a task in the working mode `coordinator`.
  The start on push in parallel with Review 1 is no exception to [ADR-902](902-no-ci-before-review-1.md) any more.
- The switch `coordinator_light_on_push` (`src/agent_hub/features.json`) alone decides whether the code of sections 1 and 2 runs.
  While it is off, no `review_1` job names light checks, check H4c refuses every light dispatch of a session with `light_not_coordinated`, and a red light check does not end the wait for Review 1.
- No pull request is left without light checks by that: in a coordinated core repository the hub starts them on the Review 1 record without a merge blocker with its job `prflow.dispatch`, whatever the working mode of the task (`docs/a38.md`, section "Review records").
- A red light check then goes to `fix_checks`, or to `rerun` where ADR-1467 allows it, as soon as Review 1 of the head has no defect: since [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md) Review 2 waits for the light checks.
- What stays of this ADR: only the hub's check H4c decides on a session's light dispatch, the light checks stay marked in `$defs/light` of `contracts/workflow-dispatch.json`, no fork's branch is ever dispatched, the gate reuses a matching dispatch (section 3), and heavy suites start only by hand.
  On a pull request they wait for green light checks of the head ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md)).
- The code of the start on push stays behind the switch; its removal is a change of its own.
- Since 2026-12-28 the text of the job follows that order as well: its last step names the dispatch only once Review 1 of the head reported no defect, never in parallel with the review.

## Later

- The hub starts the light checks itself once D-1 gives it a write credential.

## Consequences

- A task in the mode with the switch on learns a red light check minutes after its push, while its Review 1 runs, instead of after Review 1 and Review 2.
- A light check of such a head runs before any review; the guard figure of the owner (the Review 2 defect rate on the final head) is unchanged by it, since both reviews still name the final head.
- Plaintext at the hub: the light workflow names of the core repositories and the head branch of a coordinated pull request, which ADR-1137 already holds in the clear; the registration carries one more boolean.

## Alternatives considered

- **A changed CI gate with an input that names a hub-verified reason, started with auto-merge's device order and the merge account**: the gate's pinned script would need a new pin and a person's review, the device order would add coordination to the device (E-88), and auto-merge's order runs only for candidates that are no draft.
- **A commit status of the hub that the gate accepts**: the hub cannot write a status without a write credential (D-1).
- **A job of its own for the dispatch**: costs one more turn per head; the dispatch rides on the Review 1 job the session gets anyway.
