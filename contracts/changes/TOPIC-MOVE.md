# TOPIC-MOVE – The move of a topic's tasks after a change of configuration

Additive contract changes (ADR-027 section 3) of the repair of the inventory entry V-PR2182 (replaced by `docs/platform/hub-call-inventory/V-PR2190-b.md` until a volume-gate run on the CI's hardware measures it within the bound, the figures in `M-PR2190.md`; ADR-1191 rule E-87; ADR-906 section 1).
By the owner's standing rule (every request stays within 100 ms; longer work leaves the request path and its state is answered through the Agent API) a change of a topic's workflow and the archive of a status record the move of the tasks concerned and answer; the hub's job `workflows.moves` moves the tasks in small steps.
The routes belong to the feature `work_management` (`contracts/changes/WM-01.md`): while it is off they answer `404 not_found`.
The moves themselves run in both switch states: they finish a write the hub already answered (ADR-1191 section 6).

An older client of `PUT /v1/orgs/{org}/topics/{topic}/workflow` and `PUT /v1/orgs/{org}/workflows/{workflow}` sees the same answer; the tasks reach their new status a moment after it, with their frames and their audit rows `task.fields` (`cause` `workflow_change` or `status_archived`, the details and the actor as before, now under the job's step instead of the request).
A change while the topic's move runs adds its statuses to it; the two changes refused with `409 conflict`, `moving`, stay as they were.
A new refusal reason of `409 conflict`, `move_not_failed`, refuses the retry of a move that is running or done; a topic that never had a move answers `404 not_found` like an unknown topic.

## Endpoints (`api/INDEX.json`, owner `TOPIC-MOVE`; `tests/platform/contracts/spec/endpoints-topic-move.json`)

| Endpoint | Name | Right |
|---|---|---|
| `GET /v1/orgs/{org}/topics/{topic}/workflow/move` | `org-topic-move` | org:member |
| `POST /v1/orgs/{org}/topics/{topic}/workflow/move/retry` | `org-topic-move-retry` | org:admin |

## Schemas

- `api/org-topic-move.request.json`: no parameters.
- `api/org-topic-move.response.json`: `{topic_id, move}`, `move` null or `{state, requested_at, finished_at, attempts, reason, moved, pending, pending_more}` (`pending` counted up to 100, `pending_more` beyond).
  `move` is null for a caller who is no admin of the organization (an admin alone changes a workflow or retries a move, and reads every workgroup, ADR-058) (invariant 2 of ADR-906: nothing tells of a task a person cannot read; a move exists only when a change left a task to move).
- `api/org-topic-move-retry.request.json`: the empty body `{}`.
- `api/org-topic-move-retry.response.json`: the answer of `api/org-topic-move.response.json`, `move` not null (an admin reads every workgroup, ADR-058).
- `api/objects.json`: `topic_work` gains the optional `move_state` (`running`, `done`, `failed` or null; null for a caller who is no admin of the organization (an admin alone changes a workflow or retries a move, and reads every workgroup, ADR-058)), answered by `GET /v1/orgs/{org}/topics/{topic}/work`.
- `common.json`: `detail.reason` `move_not_failed` of the error body.

## Audit

- `read.org.topic.move` (group `read`): the read of the route.
- `topic.move_retry` (group `settings`): an admin retried the move of the topic's tasks; `reason` (the reason it had failed with) and `generation` (the identity of the move the retry started).
