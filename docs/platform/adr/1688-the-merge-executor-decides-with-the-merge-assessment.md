# ADR-1688: The merge executor decides with the merge assessment, and the release gate is a fact of the hub

Status: Accepted (2026-12-18, the owner's order of the hub-only merge: "ich will das vollständig umgesetzt haben, nichts anderes, jetzt umsetzen!").
Completes [ADR-1658](1658-one-merge-assessment-of-the-hub-compared-in-shadow.md) section 8 for the executor of [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) and closes its open decision D-6.
It weakens no condition of [ADR-695](695-auto-merge-per-task-and-pull-request.md), [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md), [ADR-1276](1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md) or [ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md).

- [KONZEPT](../KONZEPT.md): [E-60](../KONZEPT.md#e-60), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no
- Summary: The hub's merge executor takes its decision from the merge assessment of ADR-1658 through the executor's seam `Assessor`, instead of the fail-closed placeholder that passed nothing.
  The hub's reader keeps, beside auto-merge's facts of a head, the trusted profile of the repository and the state of the release gate of the base, such as `release gate` of `main`, and of every check its rulesets require, so a release waits until its gate passed.
  The writer stays fail-closed until the owner decides the hub's write credential (ADR-1316 D-1), so nothing is merged by this change alone.
  Amended by ADR-1660 sections 5 and 7 (pull request #1682): the owner decided D-1 for the merge on 2026-12-18, so the executor's job sets the writer on the hub's shared provider of DFX Agent's App, and the assessor refuses every request with `merge_criteria` until the owner's switch `merge_criteria_hub` is on and the hub keeps the workgroup's own merge constraints (ADR-1316 D-7).

(Numbered after its pull request, `adr/README.md`.)

## Context

- ADR-1660 built the hub's single merge executor with two seams that ship fail-closed: `Assessor` (`policy.Unassessed`, which passes nothing) and `Writer` (`policy.Unconfigured`, which writes nothing).
- ADR-1658 built the canonical merge assessment and proved it against auto-merge in a golden corpus, but no hub path called it.
- ADR-1658 D-6: the hub's facts did not carry the status contexts a base's ruleset requires, so a release whose gate had not posted could be assessed `person`.

## Decision

### 1. The assessment is the executor's assessor

- `agent_hub.mergepolicy.engine.HubAssessor` implements `Assessor`.
- `version` is the trusted policy version a request is pinned to: a hash of the assessment's contract, of the engine's revision `ENGINE` and of the approval policy the hub ships.
  It reads nothing, so it answers within the request that pins it (ADR-1191).
- `assess` runs in the executor's job only: one statement by the request's key reads its origin, the pull request as the reader keeps it and the kept facts of its head; the facts count only while they are fresh (`hubfacts.fresh`).
- A request passes only when the assessment names exactly the pinned head and its verdict is `merge`, or `person` for a person's own request (`origin` `api`), which the person ordered through the Agent under a grant the executor checks again.
- A request of the hub's automatic paths passes only with `merge`; a merge order lifts the class as ADR-1433 says.
- Every other request is refused with the first failing rule of the assessment as its reason; the executor records it as `assessment_failed`.
- Amendment of 2026-12-22 (#2043): a request whose head has no fresh facts yet is not refused.
  The assessor answers `facts_pending` (`merging.policy.FACTS_PENDING`), also where the workgroup's kept criteria found no facts to judge (`facts_unread`), since no fact of the head failed.
  The executor keeps such a request queued until the facts of its head are fresh, and refuses it `assessment_failed` with the blocker `facts_pending` only after 30 minutes (ADR-1660 section 4, amendment of 2026-12-22).

### 2. The hub's start puts it in place

- A hub that runs its jobs with the switch `merge_executor` on installs the assessor at its start (`engine.install`, `agent_hub.app`) and restores the fail-closed one at its stop.
- The writer is left as it is: `policy.Unconfigured` until the executor's job wires the writer on the hub's shared provider (ADR-1660 section 7), so without it the executor still claims nothing.
- Requests created before an install are pinned to no version and refused `policy_changed`, as ADR-1660 refuses every request of another version.
  Amended by ADR-1660 (pull request #1682): a request created before an install is pinned to `VERSION` all the same (`requests._insert`), so it is decided under these rules, not refused.

### 3. The release gate is a fact of the hub (closes ADR-1658 D-6)

- While the switch `merge_executor` is on, the reader adds to every build the key `merge_policy` (`agent_hub.mergepolicy.inputs`): the part of the trusted `.github/pr-guard.json` the profile reads, and `release_gate`.
- `release_gate` is the state on the head of every context a release into the base needs: `success`, `none`, `pending`, `missing` or `failure`, or null when it did not read.
- Since 2026-12-28 `gate_asked` says beside it whether the setting asks for the release gate of the base, so a check only a ruleset requires is never named as a missing release gate.
- Those contexts are the status `release gate` on `main` of every repository the organization's setting names ([ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md#amendment-2026-12-28-no-constant-names-a-release-gate)) and every context the `required_status_checks` rules of the base name (`GET /repos/{r}/rules/branches/{base}`, every page).
- That status is the overall status of the repository's gate workflow (ADR-1065).
- Until 2026-12-28 a constant of the hub (`inputs.DECLARED_GATES`) named agent, app and wallet-api; the setting names packages since 2026-12-27 and these three since 2026-12-28.
- The setting is the trusted source; a ruleset is only added to it: on 2026-12-18 the ruleset of `main` of this repository requires no status, contrary to ADR-1065, so a gate read from the ruleset alone would be `none` and let a release through.
- A run and a status of the same context count the worse of the two.
  Since 2026-12-27 a release gate needs its commit status: a check run of the same name alone leaves it `missing`.
- The release stages of the assessment have the rule `release_gate`: `success` passes, `none` does not apply, a state that did not read is `unknown`, every other fails.
- The reader also builds the facts of every pull request a live merge request names (`hubfacts._REQUESTED`), so a release pull request no task link names gets its facts.
  Since 2026-12-28 those of the release pull request `staging` -> `main` of DFXswiss/agent are built without a request too (`hubfacts._RELEASE`, [ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 15), because the approval that orders the merge needs them.

### 4. What stays

- The golden corpus of ADR-1658 decides every change of a verdict; it now has release cases with the gate passed, pending, missing, failed and unread.
- On 2026-12-18 the corpus has 286 cases: 158 agree, 128 explained (86 `release_flow`, 32 `stage_outside_path`, 5 `main_direct_profile`, 5 `config_unreadable`), 0 unexplained.
- A release and a pull request of a repository without staging or CI still need a person's order.
- Auto-merge's own decision does not read the new key; its facts and their parity with the device are unchanged.

## Consequences

- The executor of ADR-1660 is complete on the decision side; the pieces of an actual merge are the hub's shared provider of the one App of DFX Agent (`merging.policy.TokenSource`) and the decision D-7 behind the switch `merge_criteria_hub` with the workgroup's own constraints kept on the hub (ADR-1660 section 5).
- ADR-1658 D-6 is closed: a release waits until its gate and every check its base's rulesets require passed.
- The ruleset of `main` of this repository does not require `release gate`, so GitHub itself would not refuse a write without it; the hub's assessment holds such a release anyway.
  No admin has to change that: by the [amendment of 2026-12-27 of ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md#amendment-of-2026-12-27-red-light-checks-show-before-staging) nobody applies a ruleset that requires a check without a bypass for the owner.
- An admin of the organization names the release gate of a repository in the setting (ADR-1153); until 2026-12-27 it was a change of a constant in a protected path.
- The reader reads, per built head while the switch is on, the repository, the trusted file and the rules of the base again (mostly answered `304`) and the checks of the head when the base requires any.
