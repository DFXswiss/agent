"""The task at a glance (contracts/changes/TASK-GLANCE.md; feature `task_glance`).

- `routes`: `GET /v1/tasks/{task}/glance`, one read of the hub's database, no call to GitHub.
- `read`: the answer - the task, its state word, last step, what it waits for, its model, its subagents and the pull
  requests of the core repositories (ADR-1137) it is responsible for, with their stages.
- `stages`: the decision whether a merged change is contained in each later branch of its repository's release flow,
  from GitHub's comparisons alone (no I/O of its own: a `Source` answers).
- `github`: the `Source` of the hub's read-only GitHub App (GraphQL `Ref.compare` and the merge commits).
- `check`: the job `glance.stages` that asks it in the background, stores the stages (`hub.core_pull_stage`) and the
  reverts it finds by GitHub's revert title (`hub.core_pull_revert`), and sends the `task` frame of a task whose
  glance changed.

The tables are those of migration `20261214173809_core_pull_stages`.
"""
