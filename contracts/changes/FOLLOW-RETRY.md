# FOLLOW-RETRY – The retry of a failed sub-task follow

Additive contract changes (ADR-027 section 3) of the retry of a failed follow of a task's sub-tasks (ADR-906 section 2; the follow came with [V39](V39.md)).
By the owner's decision ("A retry command of its own for a failed follow job: yes, as a small separate pull request") a follow that ended `failed` can be taken up again for the hub's job `workitems.follow` without moving the task away and back.
The route belongs to the feature `work_management` (`contracts/changes/WM-01.md`): while it is off it answers `404 not_found`.
The right is that of a move of the task (`task:write` in its workgroup).

The retry gives the follow a new identity (its `generation`), so a late failure or end of the failed follow never touches it, and names the person who retried as its requester (a rule's follow loses its rule and run).
A follow with no sub-task left without the task's topic and no frames owed ends `done` at once, in the request.
A follow failed `keys_exhausted` may be retried; unless the topic got numbers back meanwhile, it ends `failed` again after its next step.
A new refusal reason of `409 conflict`, `follow_not_failed`, refuses the retry of a follow that is running or done; a task whose sub-tasks never followed it answers `404 not_found` like an unknown task.

## Endpoints (`api/INDEX.json`, owner `FOLLOW-RETRY`; `tests/platform/contracts/spec/endpoints-follow-retry.json`)

| Endpoint | Name | Right |
|---|---|---|
| `POST /v1/tasks/{task}/follow/retry` | `task-follow-retry` | task:write |

## Schemas

- `api/task-follow-retry.request.json`: the empty body `{}`.
- `api/task-follow-retry.response.json`: the answer of `api/task-follow.response.json`.
- `common.json`: `detail.reason` `follow_not_failed` of the error body.

## Audit

- `task.follow_retry` (group `task`): a person retried the follow of the task; `reason` (the reason it had failed with), `state` (`running`, or `done` at once) and `from_kind` (who had requested the follow before: `user` or `hub`), with `rule_id` and `run_id` when it was a rule's follow, so the rule stays traceable.
