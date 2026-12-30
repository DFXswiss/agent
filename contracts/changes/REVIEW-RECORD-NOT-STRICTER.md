# REVIEW-RECORD-NOT-STRICTER (the true head and another task's pull request) – contract changes

ADR-027 section 3 (additive).
Decision: [ADR-4405](../../docs/platform/adr/4405-a-review-record-follows-the-true-head-and-an-admins-task-may-give-it.md).
Producer: the runner (`agent_runner.operations.review_record`, `agent_runner.operations.records`) and the hub (`agent_hub.operations.review_records`, check H3f).

- `api/device-state.response.json`: `limits.api` 21.
- `api/device-operations.request.json`, `review_record`, only to a hub with `limits.api` 21:
  - Added: the optional `read` `{operation_id, head_sha}` of a review record: the newest succeeded `github.get_pull_request` of the pull request by the session's task on this device, with the head GitHub showed.
  - Added: the optional `details` (`true`): the runner reads what the answer names beside a reason.
- `api/device-operations.request.json`, `visual_record`, only to a hub with `limits.api` 21: the optional `details` (`true`), as in `review_record`.
- `api/device-operations.response.json`, `review_record`:
  - Added: the reason `other_task` of an accepted verdict without a record, with `task_id` beside it.
    It replaces `not_core` for a pull request whose row belongs to another task.
  - Added: the reason `head_not_seen` of a rejection: the hub keeps another head and could not learn within the wait whether the verdict's is newer.
    Nothing is stored, and the same verdict given again is decided anew.
  - Added: `head_sha` beside `stale_head` and `head_not_seen`, the head the hub keeps.
  - `task_id` and `head_sha` stand only in the answer to a registration with `details`; a runner before this change gets the reason alone, and it knows a reason without a sentence of its own as every other refusal.
- `audit/operation.accepted.json`: the detail `review_record` takes `other_task`.
  - Added: the optional `review_record_task` and `review_record_admin`: the task of the pull request, and the admin whose task gave the record of another task's pull request.
  - Added: the optional `review_record_moved`: the head the row left for the record's.
- `audit/operation.rejected.json`: the detail `review_record` takes `head_not_seen`.
  - Added: the optional `review_record_head`: the head the hub kept when it refused.

The result of `review.verdict` keeps its form `{refused, message}`; the message names the task or the head and the next step.
A registration whose verdict waits for an observation of the hub is answered `503 unavailable` with `Retry-After`, which every runner sends again; the first one at or after 180 s is decided.

Hub:

- Migration `20261229161742_pull_record_pull_head_read` adds `head_read_at`, `head_seen_at`, `head_confirmed_at`, `head_moved_at`, `left_read_at`, `registered_at`, `noted_by`, `head_observed` and `head_observed_at` to `hub.pull_record_pull`.
  They say when the hub's own newest read that named the head began, when the hub accepted the session's read that moved the row, when it accepted the newest one that named the head the row kept already, when the hub's own read moved the row to its head, and the operation of the newest registration.
  The trigger `pull_record_pull_left` empties the first four in every write that changes the head, whichever version of the hub writes, and keeps their newest time in `left_read_at`, which only orders the reads.
  The trigger `pull_record_pull_observed` keeps the head and time of the hub's newest read that showed one in the last two when a later read empties `facts`, whichever version of the hub reads.
  `head_at` stays the time of the newest registration, so a registration that arrives after a read of its head still gives the row its task.
  While a session's read alone names the head, `registered_at` holds that time and `head_at` is 1970, so the hub before this change, after a rollback, compares no reviews of the row and reads nothing of GitHub for it.
  The trigger `pull_record_pull_registered` keeps the order of the registrations that hub writes meanwhile.
- Migration `20261229224200_pull_record_wait` adds the table `hub.pull_record_wait`: when a waiting verdict first came.
- The hub's own read (`agent_hub.records.outside_read`) moves the head of the row, with its counts, as a registration does.
- A session's read moves it with the trust of a registered push and no more, only when the verdict that names it is accepted, and never sets `head_read_at`.
  The comparison of an earlier head's reviews (`agent_hub.pulls.review_carry`) waits for the hub's own read of a head moved this way or a registration that names it, however late that one arrives.
- The runner registers every `github.get_pull_request` outside the core repositories that showed a head, so the hub can tell the pull request of the read a verdict names, also of a second read of the same head.
- Every new statement reads or writes one row by key, and no request calls GitHub.
