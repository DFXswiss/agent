# CI-WAITS – why a check of the hub's own queue waits, for each device

Additive contract change (ADR-027 section 3) without a feature switch: two new fields of one answer and one new live frame.
The check run of a waiting check is public and says nothing about the devices (CONTRIBUTING.md, "Which machines exist is data of the hub").
Until now their reasons stood in the database alone.

## New
- `GET /v1/tasks/{task}/ci-runs` (`task:read`) answers `waiting` and `waiting_total` as well: `api/task-ci-runs.response.json`.
  `waiting` holds the checks of the task that wait for a device, whatever the page asked for, in the order of the queue, at most 40; `waiting_total` counts them all.
  Each names its run, repository, pull request, commit, name and cores, since when it waits, `why` and since when that holds.
  - `room`: every device was judged and none may take it; `devices` names each device of the workgroup with the first point it fails on.
  - `queue`: it stands behind an earlier check and was not judged.
  - `busy`: other placements of the hub went first, so no judgement was kept.
  - null: no round kept a reason yet.
- Live frame `ci_waits` `{org_id, wg_id, task_id}` (03-api.md section 5): the list of the task changed.
  It has no content and goes only to readers of the workgroup; a client reads the list again.

## The reasons of a device
- `offline`, `paused` (closed for new work), `outside` (not open to VMs of the workgroup), `organization` (assigned through the organization only), `version` (runner too old), `credit` (not available to the organization now), `refused` (refused the VM), `feature` (does not run the hub's checks).
- What its room lacks: `size` (offers no VM of this size), `cpu`, `memory`, `disk`.

## Compatibility
- A client that knows neither field nor frame goes on as before.
- A client reads the answer of a hub without the fields as no waiting check.

## Fixtures
- `task-ci-runs.response`, `ws/sse/ci_waits` and `ws/sse/frame/valid/ci-waits.json`.
