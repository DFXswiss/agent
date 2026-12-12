# TASKS-BY-PERSON – the open tasks per responsible person (owner order of 2026-12-12, 06-web.md section 5.1a)

Additive changes, only while the feature `work_management` is on (the hub refuses the parameter like an unknown one
otherwise); an older client never sends it, and the hub answers `people` only to a request that names it.

- `api/orgs-tasks-counts.request.json`, `api/me-tasks-counts.request.json`: optional `people` (`1`).
- `api/objects.json` `task_counts`: optional `people` (`task_count_people`): `items` of `{person_id, open, active}` -
  the open tasks (status `todo` or `inProgress`) per responsible person (the task's person, else the person who opened
  it - the task's `owner_id`, also for a task a person request captured, whose `task.meta` only a device signed -,
  an agent read as its user) matching every other filter of the request, and those of them whose agent works now
  (state `starting` or `working`) - the most open tasks first, then the person's ID, at most 200, and `complete`.
