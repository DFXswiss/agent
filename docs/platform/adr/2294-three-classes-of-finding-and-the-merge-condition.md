# ADR-2294: Three classes of finding and the merge condition

Status: Proposed (2026-12-23).
It amends [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) while the switch `finding_classes` is on (a merge needs no open merge blocker instead of a Review 2 with zero defects).
It amends [ADR-1658](1658-one-merge-assessment-of-the-hub-compared-in-shadow.md) and [ADR-1688](1688-the-merge-executor-decides-with-the-merge-assessment.md) (the rule `merge_blockers` of the feature stage) and [ADR-1869](1869-e93-agent-db-authority-implementation.md) (the stored decision names it).
For merges into `develop` of DFXswiss/agent its condition on Review 2 is replaced by the [amendment of 2026-12-24 of ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md#amendment-2026-12-24-merges-into-develop-of-dfxswissagent).
Since 2026-12-26 that is a setting of the organization, and [the A38 method](../../a38.md#which-reviews-ready-and-a-merge-need) alone says which reviews a merge needs.
Amended on 2026-12-28 by [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md): an open merge blocker holds every merge of the hub and of a session; for a person's merge through their own GitHub account it is a condition the person names.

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
3. Machine block: while the switch is on, the count of merge blockers takes the place of `blocks_merge`, as the concept says: a schema `a38-review/v2` second run carries `merge_blockers`, an integer `>= 0` equal to `defects`, and no `blocks_merge`; it blocks the merge exactly when `merge_blockers >= 1`.
   A first run names neither key and keeps `defects` 0; schema `a38-review/v1` is unchanged.
   While the switch is off, every parser reads exactly as before and refuses `merge_blockers` as an unknown key.
   The three parsers learn the switch; the parity fixtures of `tests/platform/fixtures/a38_review_comments` (`blockers-*`) pin each case for all three in both states.
   The hub's two copies take it from the hub's features: the pull reader, `hubfacts.build_due`, the coordinator's writes and the stored decision's job `evaluation.decide`.
   The mirror's projector (`ghmirror.projector`) takes it too, so its comparison with the core (`ghmirror.compare`) finds no difference the reading made.
   The device's copy takes it as an explicit parameter that defaults to off.
   The device learns it from the hub as it learns `pull_page_link`: the device state names it as `limits.finding_classes` (`contracts/changes/ADR-2294.md`), and the runner keeps it from every state it fetches (`agent_runner.github.review_once.take`).
   The device's pre-check of a review comment (`github.a38.check`), its approval gate (`github.approval_gate`) and its review rule (`github.review_rule`) pass it to `check_comment`, `evaluate_review_gate` and `a38_guard.assess_pull`; an older hub names no field, which is off.
   The guard that runs on GitHub (`agent_cli.a38_guard`, the action `a38-guard`) has no hub.
   A run that builds its own client reads the switch once from the switch file of its own trusted source tree, `src/agent_hub/features.json` of the revision the action is pinned at, environment `prd` (`a38_guard.finding_classes_of`).
   The action runs with `PYTHONPATH` on that tree and never on the consumer's work tree, so the read makes no GitHub request and needs no input or environment of the guard workflow.
   A tree without the file, or a file that does not read, is off, and the guard then reads every comment as before.
   So turning the switch on needs no edit of the guard or its workflows: the consumers' pin of the action at a revision whose switch file turns it on turns it on for the guard.
   The producers follow the switch: `coordinator.texts.review_record` writes `merge_blockers` on and `blocks_merge` off, and `CLASSES_PROMPT` names the key.
   The stored flag of a review (`hub.core_review.blocks_merge`) stays a boolean, derived as `merge_blockers > 0`, so no migration is needed.
   The registration of a review (`review_once`, `contracts/api/device-operations.request.json`, `contracts/changes/ADR-2294.md`) takes one of two closed shapes: `blocks_merge` as before, or `merge_blockers` in its place.
   The runner sends the count exactly when the comment carries it, and the hub registers a new Review 2 only with the count, equal to its `defects`, while the switch is on and only with the flag while it is off (`params_invalid` otherwise).
   A Review 2 with the count has its `defects` as its result, so its claim keeps `hub.review_claim.blocks_merge` null; a claim of the older shape keeps true or false.
   The hub (`operations.reviews.readable`) and the runner's message (`review_once.message`) compare only a posted review the guard reads in the switch's current state; one of the other shape is left out.
   So when the switch turns on or off on an unchanged head, the posted review the guard no longer reads is replaced by one of the new shape with the same result, and only a second one of that shape is a repetition.
4. Reduced review: while the switch is on, the coordinator's Review 1 job runs `agent a38 review-scope` with `--classes`.
   The reduced start text of a `merge` or `markdown` head then ends with the to-do list first, the to-dos the difference claims as done, the classes and harms and the doubt rule.
   It ends with the record of the class of each finding and the harm of each merge blocker (`agent_cli.a38_head_class.CLASSES_REDUCED`); its scope stays the difference.
   Off, the job and the start text are unchanged.
5. Merge: while the switch is on, the feature stage of the assessment has the rule `merge_blockers` right after `review2`: it passes when the merge blockers of the review records at the assessed head are 0, fails above, and is `unknown`, which holds the merge and never counts as met, when that head has no review record.
   The count is not the column `hub.core_pull.open_blockers`, which keeps the count of an older head after a push: the statement sums `hub.pull_record.blockers` of the records of kind `review` at exactly the head it reads (`engine.HEAD_BLOCKERS`, a read of the unique index `pull_record_review` by the pull request's key and head), and no record is NULL, the unknown count.
   The executor's read (`engine`) and the stored decision's read (`evaluation.decide`) each have one statement by the pull request's key per state of this switch and `records_decide` (`row_statement`).
   With both off it is word for word the one from before both (`_ROW`), and with `records_decide` alone the one of that switch (`_ROW_RECORDED`).
   With this switch on, `_ROW_BLOCKERS` and `_ROW_RECORDED_BLOCKERS` add that count, before the review columns, in the executor's statement and in the stored decision's alike.
   `records_decide` decides the source of Review 1 and Review 2, and this switch what blocks a merge.
   `evaluation.decide.decided` (`src/agent_hub/evaluation/decide.py`) is the one function that reads the switches for the stored decision: the job's pass calls it through `decide_switched`, the merge executor's assessor calls it directly (`mergepolicy.engine.HubAssessor`, ADR-2363), and none builds the gates and the switches itself.
   The release stages are unchanged: open to-dos never hold a release, and a release has its own rules.
   The count of to-dos is no condition.
   `engine.ENGINE` stays `"2"`: off nothing changes, and on the rule only adds a condition, so a request pinned before the switch is refused rather than let through.
   After a push the column `open_blockers` keeps the count of the older head until a review record of the new head arrives, so an earlier version of this point, which read the column, held a new head behind the older head's blockers and let a new head pass on the older head's 0 until its own record came; that version did not fail closed.
   The count at the assessed head corrects it: a new head without a record is unknown and holds, and only its own records decide.
6. To-dos: the registration of a review record (`operations.review_records.record`) stores a review record through `agent_hub.records.review.store_review`, which calls `records.store.insert_record`, and then calls `records.store.decide_review`, which writes the review columns while `records_decide` is on; neither calls the stored decision, which the job's next pass takes.
   Findings open to-dos only while this switch and the switch `task_todos` are both on (`records.review.classes`).
   Then a `task_todo` finding goes to the task responsible for the pull request (`hub.core_pull.responsible_task`, which the database keeps from `hub.core_pull_task` by the rule of ADR-1137 section 6), and a finding that names a done to-do of that task opens it again (`Finding.reopens`).
   The responsible task may be a task of another workgroup of the organization than the reviewing session's task, and its to-dos go there all the same, because ADR-1137 section 6 decides the responsible task by the pull request's links, not by workgroup.
   Check H3f decides it before anything is written: the registration reads the responsible task by the pull request's key without a lock (`records.review.responsible_of`).
   It holds that task's row where it holds the row of the session's task, both rows in one statement in the order of their IDs (`records.review.held_tasks`, `sessions.taskstate.lock_tasks`), and the pull request's row after them.
   The held row of the pull request names the responsible task again (`PULL_RESPONSIBLE_HELD`, only while both switches are on and a finding could open a to-do).
   When it is no longer the task read and held, the registration answers `503 unavailable` with `Retry-After` (`errors.busy`), stores nothing, and the runner sends it again with its backoff for a `5xx`.
   The decision then reads the held task's count of open to-dos and which named to-dos are done to-dos of it (`records.review.todo_facts`, `todo_refusal`).
   It refuses with `finding` a to-do to open again without a responsible task, of another task or not done, and with `open_todos_limit` a list that would pass 200 open to-dos.
   The registration then passes the task it held to `store_review`, so an accepted registration never meets a refusal of the storage.
   A pull request without a responsible task, and a pull request outside the core repositories, keeps its `task_todo` findings in the record and opens no to-do; one that names a to-do to open again there is refused with `finding`.
   No field of the answer says that no to-do was opened: the finding itself stays visible on the pull request's page.
   While either switch is off, the findings are stored without their `reopens`, no task is given and nothing is read first, so the statements are those of before the switches.
   In both states the storage refuses a merge blocker without its harm (`params_invalid`, reason `harm_missing`).

## Consequences

- The switch is turned on only once every guard and runner that reads or registers the review comments knows `merge_blockers`: a guard of an older revision (a runner below this change, or a guard workflow pinned in another repository at an older revision) refuses a comment that carries it.
- The change raises the runner version by one raise of kind `rule` (`runner_raises/ADR-2294.json` of the hub and the runner); it does not raise `MINIMUM`, so the hub keeps serving older runners, which read every comment as before.
- The guard's own steps of a run (`pr_lifecycle`, the environment approval) call `assess_pull` without the switch and so read with the run's switch.
  Two readers still read with the default off: the review gate of the approval of a fork's held runs (`agent_cli.workflow_approval`, its direct call of `evaluate_review_gate`), whose file the legacy rule keeps unchanged here, and the legacy coordinator of `agent_cli`.
  With the switch on, the first holds a fork's runs as not reviewed (fail closed); passing it the switch is a follow-up before the switch goes on.
- The switch is also turned on only together with or after the switch `task_todos`: the prompts ask the reviewer to read the task's to-do list first (`task.todo_list`), which exists only while `task_todos` is on.
- The switch is also turned on only once the registration of review records is merged (DFXswiss/agent#2293): `CLASSES_PROMPT` asks for a review record, and the registration stores it with the to-dos of its findings (`records.review.store_review`, `store.decide_review`, point 6).
  Independently of the to-dos, a head without a review record has an unknown merge-blocker count, and the rule `merge_blockers` holds its merge.
- The Ready rule (ADR-1298, `prflow.facts`, `operations.readying`) is not the merge assessment and keeps reading the comments' `defects`; since `defects` counts only merge blockers while the switch is on, its refusal `review2_defects` already counts merge blockers for such a comment, and moving it onto the records is a follow-up.
- The legacy coordinator of `agent_cli` (`coordinator_a38.py`) knows no hub switch and writes `blocks_merge`; every finding it reports stays a defect, which is stricter, and its comments are valid only while the switch is off.
- The statements of the Agent API are unchanged; three new statements run in the registration of a review record while both switches are on and a finding is a `task_todo`, and `tests/platform/hub/operations/test_review_records_timing.py` measures them.
  They are `records.review.RESPONSIBLE_OF`, point reads by the keys `core_repo_listed_name` and `core_pull_repo_id_number_key` and the task's primary key, `records.review.OPEN_TODOS`, one probe of the task's primary key, and `records.review.DONE`, at most 50 probes of the primary key of `hub.task_todo_item`.
  The statement that held the session's task holds the responsible task with it, two rows by the primary key in the order of their IDs.
- The registration holds the task rows after the audit lock, as it held the session's task before this change, while the writers of `agent_hub.workitems.store.LOCK_ORDER` take a task's row before the audit lock.
  Both orders exist in the hub already (for example `operations.register` and the to-do routes of `records.todos` take the audit lock first), so this change keeps the place of the existing lock and adds no order the hub's writers do not use already; aligning the hub's writers to one order is a change of its own.
