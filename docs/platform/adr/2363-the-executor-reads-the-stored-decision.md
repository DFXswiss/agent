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

1. Freeze: while `records_decide` is on, the decision's two statements of that switch (`_ROW_RECORDED`, `_ROW_RECORDED_BLOCKERS`) read `z.frozen` and the freeze's revision (`COALESCE(z.revision, 0)`), followed only by the repository revision of point 5, through `LEFT JOIN hub.merge_freeze z ON z.org_id = r.org_id`, a read by its key.
   A frozen organization is the gate `frozen` (`decide.FROZEN`, the executor's own word `executor.REQUEUED`), the first blocker before the hub-wide gates, and turns `merge` and `person` into `blocked` as they do.
   NULL (no row) and false are no freeze, as `agent_hub.merging.freeze.frozen` defines it.
   With `records_decide` off the decision reads neither the freeze nor the repository revision; only the statement with both `records_decide` and `finding_classes` off (`_ROW`) is unchanged byte for byte, while `_ROW_BLOCKERS` of `finding_classes` alone counts the merge blockers at the head (ADR-2294 point 5).
2. One computation: `decide.decided` reads the row, assesses and writes the row of `hub.core_pull_decision` as before, and returns the decision, or None for a pull request that is not open.
   `decide_switched` is built on it and answers the verdict as before.
   The decision in memory also names the merge method the facts allow and the assessment's stage, which are not stored; the table gains only the columns `freeze_revision` and `repo_revision` of point 5.
3. The executor reads the decision while both switches are on (`engine.install` sets `HubAssessor.decided` and hands it the hub's switches).
   The assessor keeps its read by the request's key (the origin and the pull request's key) and its check of the workgroup's kept constraints, and then decides the pull request through `decide.decided` in the same transaction, so the decision it acts on is the one stored.
   It passes only when the decision names the pinned head and the verdict is `merge`, or `person` for a person's request (`origin` `api`), or `person` in the feature stage for a merge order (`admitted`), with the decision's method.
   The decision is taken without an origin, and a merge order changes only the authorization of the feature stage (`assess.assess`, the class it lifts); the feature rules, the facts and every other stage do not read the order, so in a release stage an order's verdict is `person` and still does not pass.
   A decision `unknown` whose first blocker after the gates is `facts` waits for the facts (`FACTS_PENDING`) as before; a refusal of the workgroup's kept constraints comes first; every other case is refused with the first blocker and keeps every blocker; a pull request that is not open is `pull_unknown`.
   Unknown never counts as met.
4. Grant, scope, pin, origin and the workgroup's kept constraints stay checks of the request in the executor; the executor still checks the freeze itself before and after the assessment and requeues a frozen request (`executor.revalidate`).
   A decision that names the freeze first answers `policy.FROZEN`, which the executor requeues as its own freeze check does (`executor._failed`), also when the freeze ended before its second check, so a request blocked by a freeze never ends `assessment_failed`.
   With `decided` off the assessor reads no freeze, so only `revalidate` sees one and requeues it; that state has no such race.
5. One writer wins by construction: while the switch `records_decide` is on, the job's pass and the executor may decide the same pull request at the same time, and the write by the key (`decide._WRITE_GUARDED`) is one statement with two guards.
   While the switch is off the executor writes no decision, so the job's pass writes with the statement from before (`decide._WRITE`), unchanged, and every decision is stored and answered with its verdict as before.
   The freeze is an input the times do not cover: a freeze or a thaw moves neither `p.changed_at` nor `f.built_at`, and `hub.merge_freeze.set_at` comes from the application's clock, so no comparison of times can order it.
   So the freeze has a revision of its own (`hub.merge_freeze.revision`, migration `20261223215905_merge_freeze_revision`): the trigger `merge_freeze_revision` moves it forward before every insert and update of the row, a first freeze has 1, and no row counts as 0.
   The database maintains the revision in every state of the switches, and only the stored decision reads it, only while `records_decide` is on; the freeze route's statements stay byte for byte as before and it runs no statement more.
   A backup restore writes the freeze with its exported revision (migration `20261223225500_merge_freeze_revision_restore`, while `agent_hub.restoring` is on), and since an organization's export reads the freeze and the decisions in one snapshot, a restored decision never names a newer revision than its restored freeze.
   While the switch is on, the decision's read takes the revision with the freeze (`COALESCE(z.revision, 0)`), and its write stores it as `hub.core_pull_decision.freeze_revision`.
   A write with the switch off (`decide._WRITE`) leaves `freeze_revision` and `repo_revision` of an existing row as they are, so after such a write they are no description of the stored decision and only bound the next guarded write.
   This corrects the claim of an earlier version of this point and of the migration `20261223215905_merge_freeze_revision` that the column stays NULL for a decision written with the switch off.
   The repository's state is an input the times do not cover either: a reader error, a recovery, a throttled reader, a new default branch, a new name or organization, an unlisting or the end of coordination write only the repository's row (`agent_hub.pulls.store.set_read_error` among them) and move neither the head, `p.changed_at`, `f.built_at` nor the freeze revision.
   So the repository has a revision of its own as well (`hub.core_repo.decision_revision`, migration `20261223230115_core_repo_decision_revision`): the trigger `core_repo_decision_revision` moves it forward on the insert of the row and on every update that changes a column the decision reads, never backwards, and leaves it as it is while a restore runs.
   While the switch is on, the decision's read takes it as its last column (`r.decision_revision`), and its write stores it as `hub.core_pull_decision.repo_revision`.
   The row to write comes from a join of its values with the pull request, its facts, the organization's freeze and the repository by their keys, so it exists only while the head, `p.changed_at`, `f.built_at`, the freeze revision and the repository revision the computation read are still the current ones; this guards the first insert of a pull request's decision as well.
   An existing row is replaced only while the times and the two revisions the computation read are not older than the stored decision's own `source_changed_at`, `facts_built_at`, `freeze_revision` and `repo_revision`; a stored NULL is no bound.
   Of the same inputs an earlier computation never replaces a later one: the guard compares `source_changed_at`, `facts_built_at`, the two revisions and last `assessed_at` as one ordered row, so the same inputs computed again later still write, and the time of the computation, which the rules of freshness and of time read, decides only between equal inputs.
   The second guard holds under concurrent writes: under READ COMMITTED the join sees the statement's snapshot, but a write that waited on the lock of a newer writer reads the conflicting row at its newest version.
   `p.changed_at` moves forward with every write of the reader, a check, a review comment and a review record, the freeze revision with every change of the freeze and the repository revision with every change of the repository's row the decision reads.
   So a computation of older inputs, also of an older freeze or repository state, writes nothing in whichever order the two write, and the newer decision stays.
   `p.changed_at` and `f.built_at` still come from the application's clock, so two writes of the same instant or a clock that runs behind are the remaining case those two times cannot order.
   Nobody waits for a decision but another decision of the same pull request: a change of the freeze or of the repository only writes its own row, and a decision reads both rows without a lock.
   `decided` reports a write that stored nothing (`Decision.stored` false, the pass counts it `superseded`), and the executor never passes on such a decision: it waits as `facts_pending` and decides again on the newer inputs, unless the decision names the freeze, which requeues first (`engine.held`).
6. Every statement stays within 100 ms (E-87, ADR-1191): the freeze and its revision are a read by its key in the decision's read by the pull request's key, and the repository revision is a column of the repository row it reads already.
   The executor's decision is one read and one write by the pull request's key, whose guards read the pull request, its facts, the organization's freeze, the repository and the stored decision by their keys.
   `tests/platform/hub/evaluation/test_decide_timing.py` and `tests/platform/hub/merging/test_merging_timing.py` measure the reads without a freeze row, frozen and thawed, and the write of the switch off.
   They also measure the guarded write that replaces the decision, the writes of older times, of an older freeze revision and of an older repository revision, the same inputs computed earlier, and the writes behind a stored decision of newer times, of a newer freeze revision and of a newer repository revision; the freeze route's statements are measured as before.
   The hub-call inventory (`docs/platform/hub-call-inventory.md`) lists API calls by their routes, so it names neither the job nor the executor's assessment, which run outside every request.

## Consequences

- With both switches on, a merge through the Agent passes on the stored decision of its head, which every consumer can read, and no second path of the rules exists beside it.
- The executor writes the stored decision of the request's pull request right before its merge, so the pass of `evaluation.decide` and the executor store the same decision on the same data.
- `engine.ENGINE` stays `"2"`: off nothing changes, and on the decision only adds the freeze as a condition, so a request pinned before is refused rather than let through.
- Off (either switch), the decision reads no freeze and the executor assesses every request itself, exactly as before.
