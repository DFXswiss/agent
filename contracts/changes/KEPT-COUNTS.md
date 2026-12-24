# KEPT-COUNTS – The counts the hub keeps for the task counters

Additive contract changes (ADR-027 section 3) of the repair of the inventory entry V67 (`docs/platform/hub-call-inventory/V67.md`, ADR-1191 rule E-87; ADR-108 section 1b).
The counters `GET /v1/orgs/{org}/tasks/counts` and `GET /v1/me/tasks/counts` answer as before, with the same figures; a request without a person, topic, query or grouping filter now reads counts the hub keeps as tasks change, instead of every task of its workgroups.
The job `tasks.counts` keeps them and builds them for each workgroup; until a workgroup's counts are ready, its counters read every task as before while that read fits into a request (at most 5,000 tasks), and answer `counting` instead of figures above that (part 2 of #2239, below).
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

- `api/objects.json` `task_counts` (the answer of both counter routes): either the figures as before, or `{counting: {reason}}` alone (`task_counts_counting`, part 2 of #2239, Review 2 at b4948d6, finding 1).
  The hub answers it for a request the kept counts would answer (no query, grouping or second selection; with `people=1` also no person, topic or "My tasks") while they cannot answer exactly and the counted workgroups hold more than 5,000 tasks, whose present read takes longer than the 100 ms of a request (inventory V67).
  A request with a grouping never answers it, also not for its `people`: it reads every task for its groups, and its `people` are read beside them (Review 2 at 3168418, finding 2).
  `reason` is `building` while a counted workgroup's counts are built or start again (also its people counts), and `marked` while more tasks were written since the job's last round than one request folds.
  The web client shows that the tasks are being counted and asks again after five seconds while its tab is shown (a hidden tab asks nothing and asks once when shown again), the tool passes `counts: {counting: {reason}}` on; neither shows a figure for it.
  `task search` of the tool answers an empty or order-only query then with its rows and `count: {source: "hub", counting: {reason}}` without `total` (Review 2 at 3168418, finding 3).
  A client of before this change reads the answer as one of another form and shows the counters as failed, never a wrong figure.
  Part 1 (#2196) read every task in the same states; the counters of both parts now answer by this one rule.

## Audit

- `read.org.tasks.counts.status` (group `read`): the read of the route.
