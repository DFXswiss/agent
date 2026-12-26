<!-- when: before you start, give or answer a review of a pull request -->
# Reviews

A pull request needs Review 1 and Review 2 of exactly its current head, each without a defect that holds the merge.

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
  A new head needs both reviews again, also one that only merged the base or changed only Markdown.
- When the verdict answers `review_record` `not_kept`, the platform has not read the pull request yet, and no comment
  counts either.
  Once it has, a new review subagent gives the verdict.
<!-- switch end -->
<!-- switch: pull_records !pull_records_all_repositories -->
- Outside the core repositories a review is a comment.
<!-- switch end -->
<!-- switch: pull_records pull_records_all_repositories -->
- In a repository the organization does not list, a review is a record and no comment, when a session of your task
  created, pushed or rebased the pull request last.
  A second refusal `stale_head` there means that the review stays a comment.
<!-- switch end -->
<!-- switch: pull_records -->
- When the verdict answers `review_record` `not_core`, no record was stored: the review stays a comment
  (topic `reviews-by-comment`).
<!-- switch end -->

## Run a review

- Start one subagent per run, with `profile` `review` and an explicit `model_id`.
- For Review 2 use the `review2_model` that `github.get_pull_request` answers.
  When it is null, ask again later; when the field is absent, choose a model as for Review 1.
- Review 1 repeats until a pass finds no defect that holds the merge, at most five complete passes.
<!-- switch: pull_records -->
- The review subagent gives the verdict with its record itself, one per head; a second one counts as a duplicate.
- A refused record stores nothing, and its reason names what to correct.
  After `stale_head`, wait a few minutes, check that you reviewed the current head and give it once more.
<!-- switch end -->

## Give a review

- Check the pull request against the task, and name what the task asks and the change does not do.
<!-- switch: task_todos -->
- Read the to-do list first (`task.todo_list`): what stands open there is known and is not reported again.
- Check every to-do the pull request claims as done; one that is not done is a finding.
<!-- switch end -->
<!-- switch: pull_records finding_classes task_todos -->
  In the record it is a `task_todo` with the ID of the to-do in `reopens`.
<!-- switch end -->
<!-- switch: pull_records -->
- `models` of the record holds the model number each lane really ran with.
  Confirm `automerge_class` only when the text declares a class and the change belongs to it.
<!-- switch end -->
<!-- switch: !finding_classes -->
- Every defect holds the merge and is fixed in the same pull request.
<!-- switch end -->
<!-- switch: finding_classes -->

## Classes of a finding

- `merge_blocker` holds the merge: after it, something that works or holds today is worse on the target branch.
  It names one harm:
  - `build`: the build, tests or checks of the target branch fail.
  - `regression`: something that works today no longer does.
  - `security`: an access, a secret or a boundary of trust or encryption is weakened.
  - `data`: stored data is lost, corrupted or changed for good.
  - `money`: a booking, balance, price or payout becomes wrong.
  - `rule`: running code breaks a binding rule of the platform, such as the limit of 100 ms for every call.
  - `false_rule`: a binding document states something false that others act on.
- `task_todo`: the merge is a step forward, but the task is not finished with it.
  For example a missing part, test, measurement or evidence, or a defect of code behind a switch that stays off.
- `hint`: neither, and without effect, such as wording.
  A wrong sentence of the pull request text is corrected on the spot and is no finding.

Between the first two, `security`, `data` and `money` decide for `merge_blocker` and everything else for `task_todo`.
Fix a `merge_blocker` in the same pull request and a `task_todo` in a later one of the same task.
A defect the pull request neither caused nor worsened is reported once and becomes a task of its own.
<!-- switch end -->

## An objection of another session

Check it on its merits; an unfounded one does not stop your work.
