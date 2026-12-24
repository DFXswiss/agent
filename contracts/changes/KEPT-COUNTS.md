# KEPT-COUNTS – The counts the hub keeps for the task counters

Additive contract changes (ADR-027 section 3) of the repair of the inventory entry V67 (`docs/platform/hub-call-inventory/V67.md`, ADR-1191 rule E-87; ADR-108 section 1b).
The counters `GET /v1/orgs/{org}/tasks/counts` and `GET /v1/me/tasks/counts` answer as before, with the same figures; a request without a person, topic, query or grouping filter now reads counts the hub keeps as tasks change, instead of every task of its workgroups.
The job `tasks.counts` keeps them and builds them for each workgroup; until a workgroup's counts are ready, its counters read every task as before.
The new route shows the state of that job and of each workgroup; it belongs to no feature switch, because the job is the repair of a call of ADR-1191 (section 6).

## Endpoints (`api/INDEX.json`, owner `KEPT-COUNTS`; `tests/platform/contracts/spec/endpoints-kept-counts.json`)

| Endpoint | Name | Right |
|---|---|---|
| `GET /v1/orgs/{org}/tasks/counts/status` | `orgs-tasks-counts-status` | org:member |

## Schemas

- `api/orgs-tasks-counts-status.request.json`: no parameters.
- `api/orgs-tasks-counts-status.response.json`: `{job, workgroups}`, `job` `{attempts, failed_at, error, marked}` (the job's health and the marked tasks of the caller's workgroups only, Review 2 of #2196), each workgroup `{wg_id, state, generation, built, started_at, ready_at, checked_at, drifts, drift_at, catch_rounds}`.
  `catch_rounds`: the rounds of the catch-up of its count that ended without it becoming ready, because a round found more marked tasks than one step takes (part 2 of #2239, Review 2 at 609154f).
  It keeps rising while the workgroup's writes mark more tasks per round than one step takes, or while a long transaction holds the oldest snapshot back, so every round takes the marks since then again, also after the writes stopped (Review 2 at b4948d6, finding 4).

## Audit

- `read.org.tasks.counts.status` (group `read`): the read of the route.
