# Dedupe tag in the operation result

Additive change; an older runner refuses a result body with the new field (`result_invalid`, one inbound refusal in its
audit per such result) and does not keep it.
Until it is updated, on that runner:

- such a result is not an original for its duplicates, and they answer `pending` with `duplicate_of`;
- a commit a task created on an updated device is not among the task's commits (`results.task_commits`), so the formal
  check of a `github.push` or `github.rebase` of that commit, after the session moved to the older device, refuses it.

On an updated runner, a result without the field (written before the update, or by an older runner) is no original:
a duplicate of an operation that ran on another device with such a result stays `pending` with `duplicate_of` as long
as the hub holds the dedupe slot (`get_operation` there does not know the original).

Roll-out: update every runner of a workgroup.

- `events/objects.json` `body_operation_result`: optional `dedupe_tag` (`common.json#/$defs/b64u_32`) in both
  alternatives: the tag of the operation's dedupe slot (04-crypto.md section 4.10) when its registration had one.
  A
  runner takes an original's result for a duplicate only when the original carries the duplicate's own tag (03-api.md
  section 9 "Result delivery"; 05-runner.md section 12 step 6).
