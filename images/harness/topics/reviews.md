<!-- when: before you start, give or answer a review of a pull request -->
# Reviews

A pull request gets Review 1 and Review 2 of its head.
A pull request of DFXswiss/agent that changes nothing but result rows of test runs gets neither: order and await none.
Which of them Ready and a merge wait for says `docs/a38.md` of DFXswiss/agent, "Which reviews Ready and a merge need".
Each must find no defect that holds the merge at the current head.
A rule of its repository's `CONTRIBUTING.md`, or of a file in `rules/` that applies to the change, wins.
A pull request stacked on another one (`Depends on`) gets no review, Ready or merge before that one is merged and the
branch brought over; answer a platform job that asks for one earlier with the stack and what it waits for.

## Record or comment

<!-- switch: !pull_records -->
- A review is a comment on the pull request (topic `reviews-by-comment`).
<!-- switch end -->
<!-- switch: pull_records !records_decide -->
- In a core repository the review that counts is a comment (topic `reviews-by-comment`).
  The reviewer also gives it as a record at the same head: `review.verdict` with `record`.
<!-- switch end -->
<!-- switch: pull_records records_decide -->
- In a core repository a review is a record: `review.verdict` with `record`, and no review comment.
  A new head needs both again, but order none after a merge of the base or a CSV change: topic `reduced-review` first.
- When the verdict answers `review_record` `not_kept`, the platform has not read the pull request yet, and no comment
  counts either; once it has, a new review subagent gives the verdict.
<!-- switch end -->
<!-- switch: pull_records pull_records_all_repositories -->
- In a repository the organization does not list, a review is a record and no comment, when a session of your task
  created, pushed or rebased the pull request last, or your task's owner is an admin of the organization.
  `other_task` names the task whose session gives it; no comment takes its place.
<!-- switch end -->

## Run a review

- Each run is a subagent of its own, never the author, with `profile` `review`.
- Review 1 always runs on the implementer's agent program: name its `pull_request` and no `model_id`.
- Review 2 uses the `review2_model` of `github.get_pull_request`; null: ask again later, absent: name a `model_id`.
- Order no review of a head without a changed file; the hub refuses its record, Ready and merge with `no_change_yet`.
- Review 1 repeats until a pass finds no defect that holds the merge, at most five complete passes.

## Give a review

- Check the pull request against the task, and name what the task asks and the change does not do.
<!-- switch: task_todos -->
- Read `task.todo_list` first, report nothing again that stands open there, and add no finding with `task.todo_add`.
- Check every to-do the pull request claims as done; one that is not done is a finding.
<!-- switch end -->
<!-- switch: pull_records finding_classes task_todos -->
  In the record it is a `task_todo` with that ID in `reopens`, which keeps its words; each other one shows its `text`.
<!-- switch end -->
<!-- switch: pull_records -->
- The review subagent gives the verdict with its record itself, one per head; a second one counts as a duplicate.
- A refused record stores nothing, and its reason names what to correct and the next step.
- `review_record` `not_core` means that no record was stored: the review stays a comment (topic `reviews-by-comment`).
- A verdict at an unknown head waits about 200 s; after `head_not_seen` read again as `message` says and repeat it.
- `models` of the record holds the model number each lane really ran with; `get_context` names yours.
  Confirm `automerge_class` only when the text declares a class and the change belongs to it; a wrong class is a defect.
<!-- switch end -->
<!-- switch: !finding_classes -->
- Every defect holds the merge and is fixed in the same pull request.
<!-- switch end -->
<!-- switch: finding_classes -->

## Classes of a finding

- `merge_blocker` holds the merge: after it, something that works or holds today is worse on the target branch.
  It names one harm:
  - `build`, `regression`: the build, tests or checks fail; something else that works today no longer does.
  - `security`: an access, a secret or a boundary of trust or encryption is weakened.
  - `data`, `money`: stored data is lost, corrupted or changed for good; a booking, balance, price or payout is wrong.
  - `rule`: running code breaks a binding rule of the platform, such as the maximum response time of an endpoint.
  - `false_rule`: a binding document states something false that others act on.
- `task_todo`: the merge is a step forward, but the task is not finished with it.
  For example a missing part, test, document or measurement, or a defect of code behind a switch that stays off.
- `hint`: neither, such as wording; a wrong sentence of the pull request text is corrected at once and is no finding.

In doubt between the first two, `security`, `data` and `money` mean `merge_blocker` and all else `task_todo`.
Fix a `merge_blocker` in the same pull request and a `task_todo` in a later one of the same task.
An older defect that the pull request neither touches nor worsens is reported once and becomes a task of its own.
<!-- switch end -->
