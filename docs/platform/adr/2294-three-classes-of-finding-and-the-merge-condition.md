# ADR-2294: Three classes of finding and the merge condition

Status: Proposed (2026-12-23).
It amends [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) while the switch `finding_classes` is on (a merge needs no open merge blocker instead of a Review 2 with zero defects).
It amends [ADR-1658](1658-one-merge-assessment-of-the-hub-compared-in-shadow.md) and [ADR-1688](1688-the-merge-executor-decides-with-the-merge-assessment.md) (the rule `merge_blockers` of the feature stage) and [ADR-1869](1869-e93-agent-db-authority-implementation.md) (the stored decision names it).

- [KONZEPT](../KONZEPT.md): [E-80](../KONZEPT.md#e-80), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: Part two of the concept [pull request records](../pull-request-records.md#part-two-merge-blockers-and-task-to-dos), behind the switch `finding_classes` (`src/agent_hub/features.json`): a review gives every finding one of three classes, only a merge blocker holds the merge, a to-do goes to the task responsible for the pull request.
  Off, the merge condition, the review prompts and the records are exactly as before.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The owner ordered on 2026-12-23 that a review tells a finding that makes the pull request a step back apart from one that only means the task is not finished; only the first holds the merge.
- The storage of the records, their closed lists and the column `hub.core_pull.open_blockers` exist (migration `20261223134000_pull_records`, `agent_hub.records.store`): the column is the count of merge blockers of the review records of runs 1 and 2 at the pull request's current head.
- The hub's merge executor and the stored decision of every open pull request assess a head with one function (`agent_hub.mergepolicy.assess.assess`, through `engine.inputs_of`).
- The Ready rule ([ADR-1298](1298-no-ready-before-review-1-and-review-2.md)) is judged by another assessment (`agent_hub.prflow.facts.FactsAssessor` with `operations.readying`).
- The review comment's machine block (`a38-review/v2`) is read by three copies of one parser: the hub's (`agent_hub.pulls.a38_reviews`), the hub's copy of the guard (`agent_hub.automerge.rules.guard_copy`) and the device's (`agent_cli.a38_review`); an unknown key makes a block invalid in all three.

## Decision

1. Rules: `REVIEW.md` ("Three classes of finding"), the quality rules of `docs/a38.md` ("Classes of finding"), `CONTRIBUTING.md` and the `pr-review` skill state both states of the switch, so turning it on needs no edit of them.
   The classes are `merge_blocker` (with one harm of the closed list `build`, `regression`, `security`, `data`, `money`, `rule`, `false_rule`), `task_todo` and `hint`; a missing test is a to-do (owner decision of 2026-12-23), and a defect from before the pull request that it neither touches nor worsens becomes a task of its own.
   Where a reviewer cannot decide, `security`, `data` and `money` make a merge blocker and every other case a to-do.
2. Prompts: while the switch is on, the fixed prompt of each review run of the coordinator's jobs ends with `agent_hub.coordinator.texts.CLASSES_PROMPT`: the to-do list first (`task.todo_list`), the to-dos the pull request claims done, the classes, the harms, the doubt rule, defects from before, and the review record with the class of every finding and the harm of every merge blocker.
   The record the hub posts for a clean run names that prompt; the hub's notices take the switch from the hub's features (`notices.coordinator.listed`), as does the job `coordinator.writes`.
3. Machine block: a schema `a38-review/v2` block of either run may carry `classes`, an object of exactly the integer keys `merge_blocker`, `task_todo` and `hint`, each `>= 0`.
   `defects` keeps its meaning, the findings that hold the merge, and equals `classes.merge_blocker`; a second run's `blocks_merge` stays the boolean it is and is true exactly when `defects >= 1`, so it follows from the count.
   A first run keeps `defects` 0.
   All three parsers accept `classes` in both states (they are pure and know no switch) and refuse a malformed or contradictory one; the parity fixtures of `tests/platform/fixtures/a38_review_comments` pin each case for all three.
   No contract of `contracts/` describes the block, and the registration of a review (`review_once`, `contracts/api/device-operations.request.json`) keeps `defects` and `blocks_merge` unchanged, because `defects` already is the count of merge blockers.
4. Merge: while the switch is on, the feature stage of the assessment has the rule `merge_blockers` right after `review2`: it passes when `hub.core_pull.open_blockers` is 0, fails above, and is `unknown` when the hub did not read it.
   The executor's read (`engine._ROW`) and the stored decision's read (`evaluation.decide._ROW`) each take the column in their one statement by the pull request's key; no statement is added.
   The release stages are unchanged: open to-dos never hold a release, and a release has its own rules.
   The count of to-dos is no condition.
   `engine.ENGINE` stays `"2"`: off nothing changes, and on the rule only adds a condition, so a request pinned before the switch is refused rather than let through.
   After a push the column keeps the count of the older head until a review record of the new head arrives; the rule then fails closed until the new head's records count.
5. To-dos: `agent_hub.records.review.store_review` is the one function the registration of a review record calls.
   While the switch is on, it reads the task responsible for the pull request (`hub.core_pull.responsible_task`, which the database keeps from `hub.core_pull_task` by the rule of ADR-1137 section 6) by the pull request's key and gives it to `store.insert_record` as the task of the to-dos; a finding that names a done to-do of that task opens it again (`Finding.reopens`).
   A pull request without a responsible task opens no to-do.
   While it is off, no task is given and nothing is read first.
   In both states the storage refuses a merge blocker without its harm (`params_invalid`, reason `harm_missing`).

## Consequences

- The switch is turned on only once every guard that reads the review comments knows `classes`: a guard of an older revision (a runner below this change, or a guard workflow pinned in another repository) refuses a comment that carries it.
- The switch is also turned on only once the registration of review records is merged (DFXswiss/agent#2293): `CLASSES_PROMPT` asks for a review record, and until that registration calls `records.review.store_review` and `evaluation.decide.decide_switched`, nothing stores the record or opens its to-dos.
  Until then the count of open merge blockers keeps its default 0, so the rule `merge_blockers` passes for every pull request.
- The Ready rule (ADR-1298, `prflow.facts`, `operations.readying`) is not the merge assessment and keeps reading the comments' `defects`; since `defects` counts only merge blockers in a comment with `classes`, its refusal `review2_defects` already counts merge blockers for such a comment, and moving it onto the records is a follow-up.
- The legacy coordinator of `agent_cli` (`coordinator_a38.py`) knows no hub switch and writes no `classes`; every finding it reports stays a defect, which is stricter and valid in both states.
- The statements of the Agent API are unchanged; the one new statement (`records.review.RESPONSIBLE`, a point read by the key `core_pull_repo_id_number_key`) runs in the registration of a review record, which brings its own row of `docs/platform/hub-call-inventory.md`.
