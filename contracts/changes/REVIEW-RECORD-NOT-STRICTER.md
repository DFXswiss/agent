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
  - Added: `counts` (`false`) with `head_sha` beside `accepted`: the record is stored for a head the hub does not keep yet, and `head_sha` is the one it keeps.
  - All of them stand only in the answer to a registration with `details`; a runner before this change gets the reason or `accepted` alone.
- `api/device-operations.request.json`, `visual_record`, only to a hub with `limits.api` 21: the optional `details` (`true`), as in `review_record`.
- `ops/objects.json`, `result_review_verdict`: `review_record` of a stored record that does not count yet is `{accepted, decides?, counts, head_sha, message}`; the message names what makes it count.
- `api/objects.json` (`pull_record`), `review`: the optional `unseen` (`true`): this record was stored for a head the hub did not keep and counts for nothing itself.
- `audit/operation.accepted.json`, `audit/operation.rejected.json`: the detail `review_record` takes `other_task`.
  - Added: the optional `review_record_head`, `review_record_task` and `review_record_admin`: the kept head, the task of the pull request, and the admin whose task gave the record of another task's pull request.
  - Added to an accepted one: the optional `review_record_moved` (the head the row left for the record's) and `review_record_unseen` (the head the hub still keeps while the record names another one).
  - Added to an accepted one: the optional `review_record_confirmed` (the stored record a repeated verdict made count; it stored none of its own).
- `api/objects.json` (`pull_record_pull`), `api/pull-records.response.json`: the optional `wg_id`, the workgroup in which the checks of the pull request are started: that of the session that created it, else the one of the row.

The result of `review.verdict` keeps its form `{refused, message}`; the message names the task or the head.
A registration with another head than the kept one may be answered `503 unavailable` with `Retry-After` for at most three minutes, while the hub waits for an observation it makes anyway; the registration itself makes the hub read nothing at GitHub.
A runner before this change sends it again as after every such answer.
After the three minutes the record is accepted and stored at the head it names, and it counts once the hub keeps that head, where a verdict of that moment would be accepted.

## Hub

- Migration `20261229161742_pull_record_pull_head_read` adds `head_read_at`, `head_seen_at`, `noted_at`, `noted_by` and `created_wg_id` to `hub.pull_record_pull`.
  They say when the hub's own newest read that named the head began, when the hub accepted the session's read that moved the row, when a registration last named it, that registration's operation, and the workgroup whose session created the pull request.
- Migration `20261229201500_unseen_review` adds the kind `unseen_review` of `hub.pull_record`, which nothing that decides reads, and the table `hub.pull_record_wait`, when a waiting verdict first came.
- The transaction that moves the kept head to that of an unseen record writes the `review` beside it, with the time of that moment, when a verdict of that moment would be accepted (`agent_hub.records.unseen`, `agent_hub.records.guard`).
- The hub's own read (`agent_hub.records.outside_read`) moves the head of the row, with its counts, as a registration does.
- A session's read moves it with the trust of a registered push and no more, only when the verdict that names it is accepted, and never sets `head_read_at`.
- The runner registers every `github.get_pull_request` outside the core repositories that showed a head, so the hub can tell the pull request of the read a verdict names, also of a second read of the same head.
- Every new statement reads or writes one row by key, and no request calls GitHub.
