# REVIEW-RECORD-NOT-STRICTER (the true head and another task's pull request) – contract changes

ADR-027 section 3 (additive).
Decision: [ADR-4405](../../docs/platform/adr/4405-the-platform-knows-the-true-head-and-an-admin-passes-its-rules.md).
Producer: the runner (`agent_runner.operations.review_record`, `agent_runner.operations.records`) and the hub (`agent_hub.operations.review_records`, check H3f).
The starts of checks stand in [CI-START](CI-START.md).

- `api/device-state.response.json`: `limits.api` 21.
- `api/device-operations.request.json`, `review_record`, only to a hub with `limits.api` 21:
  - Added: the optional `read` `{operation_id, head_sha}` of a review record: the newest succeeded `github.get_pull_request` of the pull request by the session's task on this device, with the head GitHub showed.
  - Added: the optional `details` (`true`): the runner reads what the answer names beside a reason.
- `api/device-operations.response.json`, `review_record`:
  - Added: the reason `other_task` of an accepted verdict without a record, with `task_id` beside it.
    It replaces `not_core` for a pull request whose row belongs to another task.
  - Added: `head_sha` beside `stale_head`, the head the hub keeps.
  - Both stand only in the answer to a registration with `details`; a runner before this change gets the reason alone.
- `audit/operation.accepted.json`, `audit/operation.rejected.json`: the detail `review_record` takes `other_task`.
  - Added: the optional `review_record_head`, `review_record_task` and `review_record_admin`: the kept head, the task of the pull request, and the admin whose task gave the record of another task's pull request.
  - Added to an accepted one: the optional `review_record_moved` (the head the row left for the record's) and `review_record_unseen` (the head the hub still keeps while the record names another one).
- `api/objects.json` (`pull_record_pull`), `api/pull-records.response.json`: the optional `wg_id`, the workgroup of the row.

The result of `review.verdict` keeps its form `{refused, message}`; the message names the task or the head.
A registration with another head than the kept one may be answered `503 unavailable` with `Retry-After` for at most three minutes, while the hub waits for an observation it makes anyway; the registration itself makes the hub read nothing at GitHub.
A runner before this change sends it again as after every such answer.
After the three minutes the record is accepted and stored at the head it names.

## Hub

- Migration `20261229161742_pull_record_pull_head_read` adds `head_read_at`, `noted_at` and `noted_by` to `hub.pull_record_pull`: when the hub's own newest read that named the head began, when a registration last named it, and that registration's operation.
- The hub's own read (`agent_hub.records.outside_read`) moves the head of the row, with its counts, as a registration does.
- A session's read moves it with the trust of a registered push and no more, only when the verdict that names it is accepted, and never sets `head_read_at`.
- The runner registers a read of a pull request outside the core repositories once per head it showed, so the hub can tell the pull request of the read a verdict names.
- Every new statement reads or writes one row by key, and no request calls GitHub.
