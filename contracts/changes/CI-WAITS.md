# CI-WAITS – why a check of the hub's own queue waits, for each device

Additive contract change (ADR-027 section 3) without a feature switch: two new parameters and two new fields of one route and one new live frame.
The check run of a waiting check is public and says nothing about the devices (CONTRIBUTING.md, "Which machines exist is data of the hub").
Until now their reasons stood in the database alone.

## New
- `GET /v1/tasks/{task}/ci-runs` (`task:read`) answers `waiting` and `waiting_next_before` as well: `api/task-ci-runs.response.json`.
  They are a list of its own beside the runs: the checks of the task that wait for a device, in the order of the queue, ten a page.
  The answer names no number of them all: the hub stores none, and a request counts nothing for a page (KONZEPT E-101).
  With `waiting_run` they are those of one run alone; `waiting_before`, the `waiting_next_before` of the page before, gives the next page.
  A `waiting_before` that names no such check of the task is `400 request_invalid` with the pointer `/waiting_before`.
  Each names its run, repository, pull request, commit, name and cores, since when it waits, `why` and since when that holds.
  - `room`: at `since` every device was judged and none could take it; `devices` names each device of the workgroup with the first point it failed on then.
    It is the last stored judgement and no statement about now: the devices may have changed since, or an earlier check may hold the queue.
  - `queue`: it stands behind an earlier check and was not judged.
  - `busy`: other placements of the hub went first, so no judgement was kept.
  - null: no reason is kept now, as before its first round or after a device gave it back.
- Live frame `ci_waits` `{org_id, wg_id, task_id}` (03-api.md section 5): the list of the task changed.
  It has no content and goes only to readers of the workgroup; a client reads the list again.
- `enums/ui-views.json`: the list page `/o/:org/t/:task/ci/waiting` is reported as `other`, like the other sub-pages of the task page.

## The reasons of a device
- `offline`, `paused` (closed for new work), `outside` (not open to VMs of the workgroup), `organization` (assigned through the organization only), `version` (runner too old), `credit` (was not available to the organization), `refused` (had not taken a VM shortly before: it refused the VM of this check or of a session, or was lost before it took this check), `feature` (does not run the hub's checks).
- What its room lacks: `size` (offers no VM of this size), `cpu`, `memory`, `disk`.

## Compatibility
- A client that knows neither field nor frame goes on as before.
- A client reads the answer of a hub without the fields as no waiting check.

## Fixtures
- `task-ci-runs.request`, `task-ci-runs.response`, `ws/sse/ci_waits` and `ws/sse/frame/valid/ci-waits.json`.
