<!-- when: before you start, give or answer a review of a pull request -->
# Reviews

A pull request needs Review 1 and Review 2 of exactly its current head, each without a defect that holds the merge.
Its repository's `CONTRIBUTING.md` may set its own rule; it wins.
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
  A new head needs both reviews again; when it only merged the base, read the topic `reduced-review` first.
- When a merge of the base conflicted in nothing but CSV files, the hub keeps both reviews: order, demand and give no new
  one.
- After a clean Review 1 push nothing but a conflict resolution, or the repair of a defect Review 2 found.
- When the verdict answers `review_record` `not_kept`, the platform has not read the pull request yet, and no comment
  counts either; once it has, a new review subagent gives the verdict.
<!-- switch end -->
<!-- switch: pull_records pull_records_all_repositories -->
- In a repository the organization does not list, a review is a record and no comment, when a session of your task
  created, pushed or rebased the pull request last.
  A second refusal `stale_head` there means that the review stays a comment.
<!-- switch end -->
<!-- switch: pull_records -->
- `review_record` `not_core` means that no record was stored: the review stays a comment (topic `reviews-by-comment`).
<!-- switch end -->

## Run a review

- Each run is a subagent of its own, never the author, with `profile` `review` and, unless a job differs, a `model_id`.
- For Review 2 use the `review2_model` that `github.get_pull_request` answers.
  When it is null, ask again later; when the field is absent, choose a model as for Review 1.
- Review 1 repeats until a pass finds no defect that holds the merge, at most five complete passes.

## Give a review

- Check the pull request against the task, and name what the task asks and the change does not do.
<!-- switch: task_todos -->
- Read the to-do list first (`task.todo_list`): what stands open there is known and is not reported again.
  Never add a finding with `task.todo_add`.
- Check every to-do the pull request claims as done; one that is not done is a finding.
<!-- switch end -->
<!-- switch: pull_records finding_classes task_todos -->
  In the record it is a `task_todo` with that ID in `reopens`; the platform enters each `task_todo` as a to-do.
<!-- switch end -->
<!-- switch: pull_records -->
- The review subagent gives the verdict with its record itself, one per head; a second one counts as a duplicate.
- A refused record stores nothing, and its reason names what to correct.
  After `stale_head`, wait a few minutes, check that you reviewed the current head and give it once more.
- `models` of the record holds the model number each lane really ran with.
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
  - `rule`: running code breaks a binding rule of the platform, such as the limit of 100 ms for every call.
  - `false_rule`: a binding document states something false that others act on.
- `task_todo`: the merge is a step forward, but the task is not finished with it.
  For example a missing part, test, document or measurement, or a defect of code behind a switch that stays off.
- `hint`: neither, such as wording; a wrong sentence of the pull request text is corrected at once and is no finding.

In doubt between the first two, `security`, `data` and `money` mean `merge_blocker` and all else `task_todo`.
Fix a `merge_blocker` in the same pull request and a `task_todo` in a later one of the same task.
An older defect that the pull request neither touches nor worsens is reported once and becomes a task of its own.
<!-- switch end -->
