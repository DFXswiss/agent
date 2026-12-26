<!-- when: before you start, give or answer a review of a pull request -->
# Reviews

A pull request needs Review 1 and Review 2 of exactly its current head, each without an open merge blocker.
A new head needs both again, also one that only merged the base or changed only Markdown.

## Record or comment

- A review is a record on the platform: `review.verdict` with `record`, and no review comment.
  This holds for a core repository, and for a repository the organization does not list when a session of your task
  created, pushed or rebased the pull request last.
- When the verdict answers `review_record` `not_core`, no record was stored: the review stays a comment
  (topic `reviews-by-comment`).
- When it answers `not_kept`, the platform has not read the pull request yet, and no comment counts either.
  Once it has, a new review subagent gives the verdict: a second verdict of the same session counts as a duplicate.

## Run a review

- Start one subagent per run with `profile` `review` and an explicit `model_id`; it gives its verdict itself.
  One session gives one verdict per head, so it never gives both runs.
- For Review 2 use the `review2_model` that `github.get_pull_request` answers.
  When it is null, ask again later; when the field is absent, choose a model as for Review 1.
- Review 1 repeats until a pass finds no merge blocker, at most five complete passes.
- A refused record stores nothing, and its reason names what to correct.
- After `stale_head`, wait a few minutes, check that you reviewed the current head and give it once more.
  Outside the core repositories a second refusal means that the review stays a comment.

## Give a review

- Read the to-do list first (`task.todo_list`): what stands open there is known and is not reported again.
- Check the pull request against the task: what the task asks and the change does not do is a `task_todo`.
- Check every to-do the pull request claims as done; one that is not done is a `task_todo` that names it in `reopens`.
- Confirm `automerge_class` only when the text declares a class and the change belongs to it.
- `models` holds the model number each lane really ran with.

## Classes of a finding

- `merge_blocker`: after the merge, something that works or holds today is worse on the target branch.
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

Between blocker and to-do, `security`, `data` and `money` decide for the blocker and everything else for the to-do.
A defect the pull request neither caused nor worsened is reported once and becomes a task of its own.

## After a review

- Fix a merge blocker in the same pull request, and a to-do in a later one of the same task.
- Check an objection of another session on its merits; an unfounded one does not stop your work.
