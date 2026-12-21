# ADR-1939: The hub decides and writes Ready

Status: Accepted (2026-12-21), work package WP-29b (item RG-01) of [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md).
Moves the Ready rule of [ADR-1298](1298-no-ready-before-review-1-and-review-2.md) from the runner to the hub; builds on [ADR-538](538-a-runner-is-only-hardware.md), [ADR-820](820-a-device-decides-nothing.md), [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) and [ADR-1661](1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md).

- [KONZEPT](../KONZEPT.md): [E-78](../KONZEPT.md#e-78), [E-76](../KONZEPT.md#e-76), [E-80](../KONZEPT.md#e-80)
- Deviates from DESIGN.md: no
- Summary: When a pull request may leave draft is decided by the hub from its own facts, and the hub's own writer marks it ready; a runner only names the target in plaintext and writes no Ready.
  A runner that still decides Ready itself (one that names no target) is refused with `runner_outdated` for every `github.update_pull_request`; the hub's minimum runner version does not change.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner's rule of 2026-12-21: „sowas hat nichts auf einem runner software verloren, runner sind lim vm runner, sie lassen eine lim vm laufen“.
The runner decided Ready in `agent_runner.github.ready_rule` (`check`, `need_of`, `guard_owns`): Review 1 and a clean Review 2 of exactly the head, the Review 2 model of the base, the guard's ownership of Ready.
It ran in the pre-check and the executor of `github.update_pull_request` and in `automerge.ready`, which carried out the hub's auto-merge order `ready` with the merge account.
A change of that rule needed a runner release (ADR-1882, ADR-1932 item RG-01).
The hub already keeps every fact the rule needs: its reader's facts of each head (`hub.core_pull_facts`, `prflow.facts.FactsAssessor`), the Review 2 model it decided (`automerge.rules.policy.decide`), a person's draft hold, the links of each task (`hub.pr_link`), and one writer of the one App of DFX Agent (`merging.github_writer.AppWriter`, ADR-1660 section 7).

## Decision

### 1. The runner names the target, the hub decides at the registration (check H3e)

For every `github.update_pull_request` that passed its local checks, a runner of this change names `ready_target` in its registration (`agent_runner.github.ready_target`), only to a hub with `limits.api` 9: `wanted` false, or - for `draft` false on a pull request that is a draft at GitHub - `wanted` true with the repository, the number, the head its pre-check read and the pull request's link tag (as `merge_target` of #1905 names it).
The hub decides in the registration's transaction (`agent_hub.operations.readying.decide`, a few indexed statements, no GitHub call, ADR-1191):
the tag is a link of the session's own task (`not_own`), the repository is one whose pull requests the hub's reader keeps (`not_coordinated`), the pull request is open (`not_open`) at exactly that head (`stale_head`), the hub has fresh facts of exactly that head and base (`facts_unavailable`), no person's draft hold (`draft_hold`), Review 1 clean (`review1_missing`), Review 2 clean with the decided model (`review2_defects`, `review2_missing`), and the hub's writer can write for the organization now (`hub_writer_unavailable`).
A refusal is `rejected` with `rights_denied` and answers its reason (`ready_target: {refused}`); the session reads `ready_rule=<reason>`.
A pull request that is no draft any more is accepted with nothing to write.
Merge conditions (light checks, the text, protected paths) never decide Ready.

### 2. The hub writes Ready outside the request path

An accepted Ready records one `ready` intent of the new mode `hub` in `hub.core_pull_intent` (migration `20261221180000_core_pull_intent_hub`), keyed by the pull request, the head and the operation, and answers `ready_target: {accepted: true}`; the device's executor then writes nothing.
The job `prflow.ready` (`agent_hub.prflow.ready`, every 10 seconds) carries each such intent out at most once, like `prflow.live` (its claim and its run rows in `hub.core_pull_intent_run`): under the advisory lock of the key it revalidates the pull request (open, at the intent's head, still a draft) and asks the hub's facts again, claims it, writes outside every transaction with the merge executor's writer (`AppWriter.ready`, GraphQL `markPullRequestReadyForReview` with `WRITE` of exactly the repository), and records `done`, `refused:<code>` or `failed`.
The writer is the one the merge executor wires (`merge_executor` on, the shared provider); without it the registration refuses `hub_writer_unavailable` before an intent is recorded.

### 3. Auto-merge's Ready is the hub's write as well

When auto-merge wants a finished draft ready (`conditions.ready_wanted`), the hub records the same `hub` intent for exactly the head (`automerge.store._readied`, `readying.ordered`) instead of ordering a device; the answer's `ready` stays null.
When it cannot (no open draft at that head in the reader's row, no writer for the organization) it forgets the Ready and wants it again on the next report.
A runner of this change ignores an older hub's `ready` order and hands its `readied` notice only when no such order came with it.

### 4. Nothing of the rule stays on the device

`ready_rule.check`, `need_of`, `guard_owns`, `refusal`, `permit` and `automerge.ready` are removed; `ready_rule` keeps only the texts of the codes a device still gives (`new_pull_not_draft`, `ready_not_permitted`).
`ready_shapes` stays as the backstop: no permit for a Ready write is ever set, and `markPullRequestReadyForReview` left the allowlist of mutations, so the GitHub client refuses every Ready write of a runner.
A runner that names no `ready_target` would decide Ready itself, so the hub refuses its `github.update_pull_request` with `runner_outdated` (`compat.FACTS`, fail closed; a device that does not know the code reads `params_invalid`, the fallback of the type).
`MINIMUM` of `agent_hub.device.runner_version` does not change (ADR-1932): an older runner keeps its sessions and loses only the update of pull requests until it is updated.
There is no feature switch for the removal.

## Consequences

- Release order: the runners before the hub, as for #1905; a hub of this change refuses every `github.update_pull_request` of an older runner.
- The hub marks ready only pull requests of the repositories its reader keeps (`hub.core_repo` coordinated); elsewhere a person marks them ready (`not_coordinated`).
- The session's result of `draft` false still shows the draft: the hub writes it moments later.
- `limits.api` 9 follows ADR-1905's 8; merged before #1905, a runner of #1905 would send `merge_target` to a hub that does not know it, so #1905 merges first.
