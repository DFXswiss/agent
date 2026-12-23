# ADR-2363: The stored decision carries the freeze and the merge executor reads it

Status: Proposed (2026-12-23).
It amends [ADR-1869](1869-e93-agent-db-authority-implementation.md) (sections 3 and 4) while the switches `records_decide` and `e93_agent_db_authority` are on: the stored decision carries the freeze and has its first consumer.
It amends [ADR-1688](1688-the-merge-executor-decides-with-the-merge-assessment.md) while both are on: the executor's assessor passes on the stored decision.

- [KONZEPT](../KONZEPT.md): [E-93](../KONZEPT.md#e-93), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: While the switches `records_decide` and `e93_agent_db_authority` are on, the stored decision of a pull request also carries the organization's merge freeze, and the merge executor passes a request on that one stored decision instead of an assessment of its own.
  Off, the decision and the executor are exactly as before.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The owner ordered on 2026-12-23 that the stored decision of a pull request carries every condition of a merge, so that a merge through the Agent reads one stored decision instead of asking GitHub or reading comments.
- The scope is Review 1 and Review 2 of the newest head, no open merge blocker, the checks, the mergeability and the freeze; open to-dos never hold a merge or a release.
- `develop` has the job `evaluation.decide` with one statement per state of the switches `finding_classes` and `records_decide` ([ADR-1869](1869-e93-agent-db-authority-implementation.md), [ADR-2294](2294-three-classes-of-finding-and-the-merge-condition.md)).
  With `records_decide` the reviews come from the review columns of exactly the head, with `finding_classes` an open merge blocker counts, and the rules `checks` and `not_mergeable` fail closed.
- The decision did not read the organization's merge freeze (`hub.merge_freeze`, key `org_id`, no row is no freeze), and the executor's assessor (`agent_hub.mergepolicy.engine.HubAssessor`) assessed every request on its own beside it.

## Decision

1. Freeze: while `records_decide` is on, the decision's two statements of that switch (`_ROW_RECORDED`, `_ROW_RECORDED_BLOCKERS`) read `z.frozen` as their last column through `LEFT JOIN hub.merge_freeze z ON z.org_id = r.org_id`, a read by its key.
   A frozen organization is the gate `frozen` (`decide.FROZEN`, the executor's own word `executor.REQUEUED`), the first blocker before the hub-wide gates, and turns `merge` and `person` into `blocked` as they do.
   NULL (no row) and false are no freeze, as `agent_hub.merging.freeze.frozen` defines it.
   The statements of `records_decide` off (`_ROW`, `_ROW_BLOCKERS`) are unchanged byte for byte.
2. One computation: `decide.decided` reads the row, assesses and writes the row of `hub.core_pull_decision` as before, and returns the decision, or None for a pull request that is not open.
   `decide_switched` is built on it and answers the verdict as before.
   The decision in memory also names the merge method the facts allow and the assessment's stage; the table and its columns are unchanged, and no migration is needed.
3. The executor reads the decision while both switches are on (`engine.install` sets `HubAssessor.decided` and hands it the hub's switches).
   The assessor keeps its read by the request's key (the origin and the pull request's key) and its check of the workgroup's kept constraints, and then decides the pull request through `decide.decided` in the same transaction, so the decision it acts on is the one stored.
   It passes only when the decision names the pinned head and the verdict is `merge`, or `person` for a person's request (`origin` `api`), or `person` in the feature stage for a merge order (`admitted`), with the decision's method.
   The decision is taken without an origin, and a merge order changes only the authorization of the feature stage (`assess.assess`, the class it lifts); the feature rules, the facts and every other stage do not read the order, so in a release stage an order's verdict is `person` and still does not pass.
   A decision `unknown` whose first blocker after the gates is `facts` waits for the facts (`FACTS_PENDING`) as before; a refusal of the workgroup's kept constraints comes first; every other case is refused with the first blocker and keeps every blocker; a pull request that is not open is `pull_unknown`.
   Unknown never counts as met.
4. Grant, scope, pin, origin and the workgroup's kept constraints stay checks of the request in the executor; the executor still checks the freeze itself before and after the assessment and requeues a frozen request (`executor.revalidate`).
5. Every statement stays within 100 ms (E-87, ADR-1191): the freeze is a read by its key in the decision's read by the pull request's key, and the executor's decision is one read and one write by the pull request's key.
   `tests/platform/hub/evaluation/test_decide_timing.py` and `tests/platform/hub/merging/test_merging_timing.py` measure the reads without a freeze row, frozen and thawed.

## Consequences

- With both switches on, a merge through the Agent passes on the stored decision of its head, which every consumer can read, and no second path of the rules exists beside it.
- The executor writes the stored decision of the request's pull request right before its merge, so the pass of `evaluation.decide` and the executor store the same decision on the same data.
- `engine.ENGINE` stays `"2"`: off nothing changes, and on the decision only adds the freeze as a condition, so a request pinned before is refused rather than let through.
- Off (either switch), the decision reads no freeze and the executor assesses every request itself, exactly as before.
