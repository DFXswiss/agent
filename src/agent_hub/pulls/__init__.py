"""The pull requests of the core repositories, read and kept by the hub itself (ADR-1137).

- `core_repos`: the versioned list `core_repos.json` of the core repositories of `docs/a38.md` (section 1).
- `sync`: the job `pulls.sync_repos` writes that list into `hub.core_repo` and `hub.core_branch` (section 1).
- `queue`: the in-process dirty queue that the webhook routing fills and the pull reader drains (section 3).
- `github_app`: the hub's own read-only GitHub App client (section 2).
- `reader`: the job `pulls.read`, the pull reader and its reconciliation (sections 2 and 3), with `graphql` (its
  queries and the parsing of GitHub's answers), `rules` (the state computed at write time, section 5), `store` (the
  writes and change rows) and `a38_reviews` (the hub's copy of the A38 review parser, section 5).

The tables are those of migration `20261214110324_core_pulls` (section 4).
"""
