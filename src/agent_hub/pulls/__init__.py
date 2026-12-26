"""The pull requests of the core repositories, read and kept by the hub itself (ADR-1137).

- `core_repos`: the versioned list `core_repos.json` of the core repositories of `docs/a38.md` (section 1).
- `sync`: the job `pulls.sync_repos` writes that list into `hub.core_repo` and `hub.core_branch` (section 1).
- `queue`: the in-process dirty queue that the webhook routing fills and the pull reader drains (section 3).
- `github_app`: the hub's own read-only GitHub App client (section 2).
- `tasks`: the responsible task of a core pull request - the device list, the links of `hub.core_pull_task` and the
  read of the responsible task (section 6).
- `derive`: the CI rollup and the fields computed at write time (class, `counted`, `merge_ready`, `release`,
  `on_head`; section 5), shared by the reader and the webhook routing.
- `handoff`: the webhook routing - a verified delivery of a listed repository written at once and its reads queued
  (section 3).
- `frames`: the live frame `pulls` (`{org_id}`) after a write that changed something (section 7).
- `reader`: the job `pulls.read`, the pull reader and its reconciliation (sections 2 and 3), with `graphql` (its
  queries and the parsing of GitHub's answers), `rules` (the reader's own facts for `derive`: the newest review per
  run and GitHub's rollup state `ci_of`), `store` (the writes and change rows) and
  `a38_reviews` (the hub's copy of the A38 review parser, section 5).
- `lists`: the lists of test runs and response times of the core repositories, read by the reader (ADR-2784).

The tables are those of migration `20261214110324_core_pulls` (section 4) and, for `lists`, those of migration
`20261226090000_core_lists`.
"""
