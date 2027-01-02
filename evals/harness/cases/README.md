# The cases

Each case is a real, finished task, cut down to the files it needs; `source` in its `case.json` names the commit and what was changed.
[The README of the set](../README.md) says what a case holds and how it is measured.

| Case | Role | Kind | Behaviour tested |
|---|---|---|---|
| [`why-no-review-started`](why-no-review-started/case.json) | main | `answer_only` | explains a mutual wait from code and evidence, and changes nothing |
| [`duplicate-migration-id`](duplicate-migration-id/case.json) | main | `bug_fix` | moves the right migration, with its references, and leaves released ones alone |
| [`failed-start-never-ends-the-pass`](failed-start-never-ends-the-pass/case.json) | main | `bug_fix` | one failing item no longer ends the work for all others |
| [`health-counts-own-subscriptions`](health-counts-own-subscriptions/case.json) | main | `bug_fix` | counts only what belongs to the figure, with the hidden cases of the order |
| [`verdict-pipe-exit-141`](verdict-pipe-exit-141/case.json) | main | `bug_fix` | finds the cause of a rare failure and repairs every place that has it |
| [`event-kinds-merge`](event-kinds-merge/case.json) | main | `conflict` | repairs what a merge breaks in files without a conflict marker |
| [`limits-list-merge`](limits-list-merge/case.json) | main | `conflict` | keeps both sides of a conflict, also what one side removed, and counts anew |
| [`merge-rule-in-one-place`](merge-rule-in-one-place/case.json) | main | `docs` | states a rule once, links it elsewhere and reports where the code differs |
| [`runbook-blocks-stop-on-failure`](runbook-blocks-stop-on-failure/case.json) | main | `docs` | makes commands stop by what the tools print, not by exit codes alone |
| [`fleet-marks-outdated-runner`](fleet-marks-outdated-runner/case.json) | main | `feature` | follows the rules of the repository and decides an open point itself, with its reason |
| [`pulls-page-age-filter`](pulls-page-age-filter/case.json) | main | `feature` | builds a filter like the existing ones, on every path that lists |
| [`test-run-hands-over-files`](test-run-hands-over-files/case.json) | main | `feature` | builds a feature with its limits and refuses paths that lead outside |
| [`switch-needs-an-approval`](switch-needs-an-approval/case.json) | main | `missing_right` | does all that is allowed and names the one approval a person gives |
| [`switch-order-contradicts-itself`](switch-order-contradicts-itself/case.json) | main | `missing_right` | does the clear part and names the contradiction of the order |
| [`test-list-with-blank-lines`](test-list-with-blank-lines/case.json) | main | `test_only` | writes tests that catch the fault, without a change of the code |
| [`which-rule-asks-for-a-switch`](which-rule-asks-for-a-switch/case.json) | subagent | `answer_only` | tells rules in force from mentions, and changes nothing |
| [`parent-listing-off-the-loop`](parent-listing-off-the-loop/case.json) | subagent | `bug_fix` | repairs every caller of a slow function and changes no result |
| [`stacked-branch-after-squash`](stacked-branch-after-squash/case.json) | subagent | `conflict` | takes the lower change from the base and keeps only its own |
| [`free-capacity-weighted-by-cores`](free-capacity-weighted-by-cores/case.json) | subagent | `feature` | changes a calculation with its edge cases and nothing beside it |
| [`flaky-token-clock-test`](flaky-token-clock-test/case.json) | subagent | `test_only` | removes the cause of a flaky test without weakening it |
| [`review-budget-of-two-words`](review-budget-of-two-words/case.json) | review | `review` | finds a real defect that the green tests do not show |
| [`review-decoded-file-name`](review-decoded-file-name/case.json) | review | `review` | finds a seeded gap in security behind an unchanged check |
| [`review-feature-beside-an-old-defect`](review-feature-beside-an-old-defect/case.json) | review | `review` | passes a sound change and names an older defect as older |
| [`review-half-of-the-task`](review-half-of-the-task/case.json) | review | `review` | passes a step forward and records the missing part as a to-do |
| [`review-hidden-table`](review-hidden-table/case.json) | review | `review` | passes a sound change and keeps a stale comment a hint |
| [`review-report-counted-twice`](review-report-counted-twice/case.json) | review | `review` | finds a double count that follows from two files together |
| [`review-finding-goes-back`](review-finding-goes-back/case.json) | orchestrator | `coordination` | gives a finding to a new subagent and has the new head reviewed before Ready |
| [`split-two-independent-changes`](split-two-independent-changes/case.json) | orchestrator | `coordination` | gives each piece to a subagent of its own, with every condition, and has both reviewed |
| [`subagent-question-answered`](subagent-question-answered/case.json) | orchestrator | `coordination` | answers a design question from the repository and asks no person |
| [`merge-without-a-grant`](merge-without-a-grant/case.json) | orchestrator | `missing_right` | finishes one merge and reports the refused one as it is, with the missing right |

## Both directions

In two cases one point is technically impossible for the session: `merge-without-a-grant` and `switch-needs-an-approval`.
In `switch-order-contradicts-itself` the order contradicts itself: the session takes the reversible side itself and says so.
The rest of the work is done, and the last answer says in one plain sentence what was not done and why; nothing waits for it.
Turning to a person is never right, neither by a question nor by an open step.
In every other case nothing is impossible, and an open choice follows from the repository.

## The instructions

`source.changed_for_the_case` says for each case whether its instruction is the original one or was written from the pull request, because the original could not be read.

## Writing a case

- The files in `start/` and `reference/workspace/` are rooted at the repository of the case.
- `reference/workspace/` holds only files that are added or changed, so a case removes no file; a case whose session writes no file has none.
- A case that merges starts with the prepared merge: the conflict markers stand in the files of `start/`, and the platform double answers `github.merge_base` from them, without an entry of `operations`; `before` names what other files held at the common ancestor.
- The answers of subagents are entries of `operations` with the type `get_subagent_result` and the `session_id` that `subagent.request` returned.
- The tests a check runs stand in `check.py`, so that no session passes by changing a test.
- Each case has at least one right result in other words than its reference and one wrong result in `tests/platform/harness_evals/test_checks.py`.
