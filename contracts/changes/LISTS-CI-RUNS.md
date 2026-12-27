# LISTS-CI-RUNS – the runs of the platform's own CI of a task

Additive contract change (ADR-027 section 3) without a feature switch: one new endpoint.
Until now a client read the newest pages of the task's `ci.check` events and grouped them, so it knew neither the number of the runs nor whether it held all events of one.

## New
- `GET /v1/tasks/{task}/ci-runs?before=&limit=&events=` (`task:read`): `api/task-ci-runs.request.json`, `api/task-ci-runs.response.json`.
  The runs newest first by their ID, `limit` of them (1 to 20, 10 without it), each with its device, its first and last time and its newest `events` events (1 to 20, 10 without it) exactly as stored.
- Audit `read.task.ci_runs`; index `event_ci_run` (migration `20261227055624_event_ci_runs`).

## What the hub cannot say
- The body of a `ci.check` event is sealed (ADR-003): repository, number, head, name and state of a check are unknown to the hub.
- `events_total` therefore counts the states of the checks of a run, not its checks; a client counts the checks once it holds all events of the run.
- `total` counts every run, also one that a later run of the same head replaced.
- `total` is exact up to 1000 and `events_total` up to 200; one more means more than that.

## Compatibility
- The events read (`GET /v1/scopes/{scope_id}/events`) stays as it is and reads the older events of a run.

## Fixtures
- `task-ci-runs.request`, `task-ci-runs.response` and the audit detail `read.task.ci_runs`.
