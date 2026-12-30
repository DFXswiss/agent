# REVIEW-1-PULL – a Review 1 names its pull request, and its record names only models that ran

The decision is [ADR-4487](../../docs/platform/adr/4487-review-1-runs-the-implementers-agent-program.md).

ADR-027 section 2 (additive, by `limits.api`).
The hub chose the program of a Review 1 by the newest push of the task, which can belong to another pull request.
It took the models of a review record as the reviewer named them.

## Added

- Contract: `ops/objects.json`, `params_subagent_request`
  - Added: the optional `pull_request` with `repo` and `number`, the pull request a Review 1 is for.
- Contract: `api/device-operations.request.json`, the branch of a passed local check
  - Added: `review_pull` with `tags`, 1 to 65 pairs of `epoch` and `tag`: the pull request by its link tag under each key epoch of the workgroup the device holds, the current one first.
  - Only for a `subagent.request` that names `pull_request`, and only to a hub of `limits.api` 23.
- Contract: `api/device-operations.response.json` and `audit/operation.rejected.json`
  - Added: the reason `review_model` of `review_record`: a Review 1 names a model none of its lanes ran.

## Hub

- `agent_hub.agents.implementer` reads who pushed to the pull request last, else who pushed last in the task.
  A push whose pull request no device reported counts for two minutes, and without a time limit while the named pull request is the only one linked to the task.
- Migration `20261230123107_review1_implementer`: the partial indexes `pr_involvement_pushed` and `operation_task_pushed`, built concurrently.
- `agent_hub.operations.review_records` compares the models of a Review 1 with those of the giving session and its direct children.
- `limits.api` is 23.

## Runner

- `agent_runner.operations.review_pull` names the tags; the repository and the number stay in the sealed parameters.
- `operations.review_record` says what to correct after `review_model`.

## Fixtures

- `api/device-operations.request/valid/review-pull.json`, `invalid/review-pull-without-tags.json` and `invalid/rejected-with-review-pull.json`.
- `audit/operation.rejected/valid/review-record-model.json`.

## Compatibility

- An older runner with this hub: it refuses the parameter `pull_request` as unknown and names no `review_pull`, so the newest push of the task decides, as before.
  It reads `review_model` as a reason it does not know and names it.
- This runner with an older hub: it sends no `review_pull`, and the newest push of the task decides.
- The runner version rises by the raise file `runner_raises/PR-4517.json`, kind `rule`; `MINIMUM` stays.
