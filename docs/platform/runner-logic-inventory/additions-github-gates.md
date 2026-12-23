# Runner logic inventory: additions for the GitHub gates

On 2026-12-21 ADR-1882 had to raise the hub's minimum runner version to 7 for a business rule (the Review 2 model of a
base) that the runner's GitHub gates read, and a hub that went live before the runners started no new session of the
DFX organization ([ADR-1932](../adr/1932-the-minimum-runner-version-rises-for-vm-operation-only.md)).
The module table had called these gates "none - decides no work" ("measurements", "its refusal is the own check of the
operation"); they decide whether a pull request leaves draft and whether a merge or an auto-merge attempt may go, which
is a rule of the platform, not a property of the device.
Each is recorded here with the verdict `moves`, package WP-29.
Line numbers refer to b4a8ee6.
RG-04 is removed since WP-29a (its section below names what went).

## Modules

`src/agent_runner/github/ready_rule.py` | RG-01
`src/agent_runner/github/ready_shapes.py` | RG-01
`src/agent_runner/github/review_rule.py` | RG-02
`src/agent_runner/github/review2_decision.py` | RG-02
`src/agent_runner/github/checks_rule.py` | RG-03 (removed by #2106, 2026-12-22)
`src/agent_runner/github/automerge.py` | none since WP-29a (RG-04 removed)

## Items

### RG-01  When a pull request may leave draft
- where: `src/agent_runner/github/ready_rule.py` `check` (137), `need_of`, `hold_of`, `own_accounts`, `refusal`, `permit`; `src/agent_runner/github/ready_shapes.py` (the permit the client requires for every write that leaves draft); called from `text_gate.ready_checked`, `pull_update` and `automerge.py` (1077)
- names: `agent_runner.github.ready_rule:check`, `agent_runner.github.ready_rule:need_of`, `agent_runner.github.ready_rule:hold_of`
- kind: policy-check, admit
- decides: whether `github.update_pull_request` with `draft` false and a `ready` of an auto-merge order may take a pull request out of draft (ADR-1298, ADR-1905): a person's draft hold (`hold_of`), a valid Review 1 and a clean Review 2 of exactly the head, the Review 2 model of the base, and both reviews without a model where no rule serves the base.
- inputs: GitHub reads with the session's identity (the pull request, its issue timeline for a person's draft hold, the review comments of the head), the accounts the client acts as (`own_accounts`), the approval policy shipped with the runner release, `review2_models` of the device state.
- hub knows today: nothing of the outcome but a failed operation or the notice `ready_refused`; it decides the Review 2 model itself (`agent_hub.automerge.rules.policy.decide`) and has its own copy of the review facts (`agent_hub.automerge.rules.review`).
- two devices differ: runners of two releases take the same pull request out of draft or refuse it by their own copy of the rule; a change of the rule (ADR-1882; the open pull request #1905) needs a runner release, and a hub that relies on it needs a higher minimum runner version.
- verdict: moves
- why: when a pull request may leave draft is a rule of the platform; the hub decides merges from its own GitHub reads (ADR-1660) and is to decide Ready the same way once the follow-up of ADR-1932 lands; the device carries out only a hub's order or nothing; the client's permit stays only as the backstop that no path writes Ready without that order.
- adr538: P4
- risk: high
- moved: WP-29b (#1939, 2026-12-21).
  The hub decides Ready from its own facts - a link of the session's own task (its tag and the hub's own
  `hub.core_pull_task`), no person's draft hold as ADR-1905 reads it (`hubfacts.READY_HOLD`: only a person's Ready
  ends a person's `convert_to_draft`; whoever asks, also where the trusted guard file sets `lifecycle.auto_ready`),
  Review 1 and a clean Review 2 of exactly the head with the Review 2 model it decided - at the registration of
  `github.update_pull_request` (check H3e, `agent_hub.operations.readying`, `ready_target` in plaintext from the
  runner) and for auto-merge's Ready (`agent_hub.automerge.store._readied`); its own writer marks the draft ready
  outside the request path (`agent_hub.prflow.ready` with the organization's `pull.lifecycle` writer of the coordinator role, `prflow.live.GitHubWriter`, by the node ID the central reader keeps).
  `ready_rule.check`, `need_of`, `hold_of`, `own_accounts`, `refusal` and `permit` and `automerge.ready` are gone; the device names
  the target only (`ready_target.py`) and `ready_shapes` refuses every Ready write of a runner.
  The check is gated on the runner feature `ready.hub`, so hub and runners may be released in any order.
  An older runner of version 7 or later registers as before and keeps its own old rule, which takes the hub's Review 2
  model, until it is updated.
  A runner below 7 or of an unknown version is refused `runner_outdated` in H3e and gets no `ready` order of auto-merge
  (ADR-1932 as amended by #2104, `policy.GATE_WORK_MINIMUM`); the hub's minimum runner version stays 6.

### RG-02  Which reviews a merge needs into a base, and which model Review 2 must name
- where: `src/agent_runner/github/review_rule.py` `requirement` (307), `facts` (326), `code` (249), `refusal` (338), `central_model` (267), `governed_model` (286), `review2_of` (151), `_counted` (174); `src/agent_runner/github/review2_decision.py` `take` (44), `model` (58); `src/agent_runner/github/approval-policy.json` (`bases.*.review2_model`, `review2_model_preferred`)
- names: `agent_runner.github.review_rule:requirement`, `agent_runner.github.review_rule:code`, `agent_runner.github.review2_decision:model`
- kind: policy-check, local-state
- decides: which A38 reviews `github.merge`, an auto-merge attempt the hub ordered and the Ready rule ask for into a base, and the model Review 2 must name on every pass lane there.
- inputs: the A38 review comments of the head, the approval policy shipped with the runner release, the newest device state's `review2_models` (kept in the daemon's memory).
- hub knows today: it decides the model (`policy.decide`) and sends it; it does not learn which model the device applied.
- two devices differ: a runner of version 6 takes the base's `review2_model`, one of version 7 the hub's decision; after a restart and before the first device state the gates refuse (`decision_missing review2_models`).
- verdict: moves
- why: the review requirement of a base is the hub's rule; the hub judges the review facts with its own copy (`agent_hub.automerge.rules.review`) and the device keeps neither the policy nor the decision.
- adr538: P4
- risk: high
- done: WP-29c (2026-12-21) removed the review rule from the pre-check of `github.merge` (`merge.merge_check`, its reads of `review_serves`).
  Which reviews and which Review 2 model a merge needs is decided only by the hub's merge executor (`agent_hub.mergepolicy.assess`, Review 1 and Review 2 of exactly the pinned head with the model `agent_hub.automerge.rules.policy.decide` names).
- done: the auto-merge attempt's re-check goes with RG-04 (WP-29a, #1938), the Ready rule with RG-01 (WP-29b, #1939); no other merge or Ready path of the runner reads the rule.
- remaining: two readers decide no merge and no Ready - the review facts of a merged pull request the hub asks for (`contexts.obligations.facts_of`, `read_reviews` of `POST /v1/device/pr-outcomes`) and `review2_model` of the answer of `github.get_pull_request` (`pulls.review2_of`, a hint to the session).
  Both take the model from `review2_decision` (the hub's `review2_models`, else the shipped policy's `review2_model`).
  Moving them needs the hub to name the measurement and the hint (an answer field), a contract change of its own.
- guard: `tests/platform/hub/device/test_runner_minimum_vm_only.py` (`ALLOWED`, `PENDING`) fails when any other module of `agent_runner` or `agent_guest` imports `review_rule`, `checks_rule` or `review2_decision` or reads a Review 2 model key, and when an allowed module no longer does (the list only shrinks).

### RG-03  Which light checks a merge needs on the head
- where: `src/agent_runner/github/checks_rule.py` `light_of` (73), `judge` (89), `code_of` (115), `light_for` (151), `refusal` (165)
- removed by #2106 (2026-12-22): the module is gone from the runner; its frozen copy `tests/platform/hub/automerge/rules/checks_rule_original.py` is the parity reference of the hub's rule.
- names: `agent_runner.github.checks_rule:light_of`, `agent_runner.github.checks_rule:judge`, `agent_runner.github.checks_rule:refusal`
- kind: policy-check
- decides: which workflows of the trusted `.github/pr-guard.json` must have run and passed on the head before `github.merge` or an auto-merge attempt goes, and which refusal code follows a missing or failed run (ADR-1153 decision 10).
- inputs: the trusted guard file at the default branch's tip, the workflow runs of the head, the base and the labels of the pull request.
- hub knows today: its own light-check facts for the hub's merge (`agent_hub.automerge.rules.light`); not the device's judgement.
- two devices differ: runners of two releases judge the same runs differently once the rule changes.
- verdict: moves
- why: the merge condition is the hub's (ADR-1660: one merge executor); the device judges no checks.
- adr538: P4
- risk: high
- done: WP-29c (2026-12-21) removed the light-check rule from the pre-check of `github.merge` (`merge.merge_check`, its reads `LIGHT_READS`): the hub folds the light checks of the head into its fact `checks` (`agent_hub.automerge.rules.gate.light_passes`), which its merge executor refuses.
- remaining: the module's last caller is the auto-merge attempt (`automerge.carry_out`), which WP-29a (#1938) removes; the module is deleted with the merge of develop after #1938 (the guard test's `ALLOWED` entry goes with it).

### RG-04  The device re-judges an auto-merge attempt the hub ordered
- where: `src/agent_runner/github/automerge.py` `carry_out` (851) and its re-check before the merge (719-723: `merge.text_refusal`, `review_rule.refusal`, `checks_rule.refusal`), the separation check over `review_rule.facts` (802), the Ready rule (`ready_rule.check`, 1077)
- names: `agent_runner.github.automerge:carry_out`
- kind: policy-check
- decides: that an attempt the hub already ordered is refused on the device when the device's own copy of the text, review, light-check or Ready rule refuses it.
- inputs: the order of the hub, GitHub reads of the head, the rules of RG-01 to RG-03 and `text_rules`.
- hub knows today: the outcome of the attempt and its refusal code.
- two devices differ: the same order is carried out by one release and refused by another.
- verdict: removed
- why: the hub decides auto-merge (ADR-695, ADR-1316 P5) from its own facts and merges with its own merge executor (ADR-1660); a device merges nothing.
- adr538: P4
- risk: medium
- done: WP-29a (2026-12-21) removed `carry_out` and everything only it used (the merge checks, the duties check, the merge call and the attempt's use of `github.merge`'s lock).
- done: the hub never orders a device to merge; a candidate it cannot hand to its executor waits with `executor_unavailable`, `out_of_scope` or `constraints_unjudged` and is decided again at its next report.
- done: a runner records an attempt an older hub still orders `outdated` with no GitHub write; an attempt a device already held before the deploy is still reported and settled.
