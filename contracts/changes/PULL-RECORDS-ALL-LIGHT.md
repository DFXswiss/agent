# PULL-RECORDS-ALL-LIGHT – the light checks start on the Review 1 record outside the core repositories

The concept is [pull request records](../../docs/platform/pull-request-records.md), section "Light checks, Ready and the prompts outside the core repositories".

Additive contract change (ADR-027 section 3) behind the feature switch `pull_records_all_repositories` (`src/agent_hub/features.json`, off), which needs `pull_records` as well.
While either switch is off no Review 1 record queues a start, the new routes do not exist or answer no start, and nothing changes for a device.

## Added

- Hub migration `20261224090000_ci_start_record`: `hub.ci_start` gains `origin` (`person` by default, or `record`), `task_id`, `operation_id` and `for_device`, `actor_id` may be null for the origin `record`, the reasons `no_light_workflows`, `not_dispatchable` and `workflow_changed`, and the partial index `ci_start_open_device`.
- Contract: `api/device-light-starts.request.json` and `api/device-light-starts.response.json`
  - Added: `GET /v1/device/light-starts`, right `device:session`, read audit `read.device.light_starts`.
  - The answer is `{starts: [{id, task_id, operation_id, repo, number, head_sha, created_at}], cut}`: the oldest 20 open starts of the calling device whose head is still the head the hub keeps.
- Contract: `api/device-light-start-post.request.json` and `api/device-light-start-post.response.json`
  - Added: `POST /v1/device/light-starts/{start}` with `{outcome: taken, reason: null}` or `{outcome: refused, reason}`, answered `{state}`.
  - `409 conflict` with the reason `ended`, `not_the_head` or `expired`, `404 not_found` for a start of another device.
- Contract: `audit/read.device.light_starts.json` and the action `read.device.light_starts` in `enums/audit-actions.json`.
- Contract: `audit/pr.ci_start.json`: the event `queued` (actor `hub`) and the reasons `no_light_workflows`, `not_dispatchable` and `workflow_changed`.

## Compatibility

- A hub without the change has no column `origin`; its reads of `hub.ci_start` join `hub.core_pull` and so never read a start of the origin `record`.
- The CI controller's read and end of a person's start name the origin `person`, so a start of a record never reaches it.
- A runner without the change never reads the new route: a start it would have taken expires after an hour, and the light checks of that head do not start by themselves.
