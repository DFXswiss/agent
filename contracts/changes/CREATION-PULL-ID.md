# CREATION-PULL-ID – a creation names GitHub's ID of its pull request

The decision is [ADR-695](../../docs/platform/adr/695-auto-merge-per-task-and-pull-request.md), addendum of 2026-12-31.

This is an additive contract change (ADR-027 section 3) without a feature switch; the owner asked for none.
A creation of a core pull request counts only for the incarnation of the repository whose pull request it created, not for the pull request of the same number after the repository was replaced under the same name, apart from the two gaps named under Hub.

## Added

- Contract: `api/device-pr-involvement-post.request.json`
  - Added: `pull.id`, GitHub's ID of the pull request, only for the roles `created` and `adopted`; another role is `400 request_invalid` at `/pull/id`.
  - The device takes it from the result of `github.create_pull_request` (`id`); a result without one sends none.
  - Fixtures: `api/device-pr-involvement-post.request/valid/core-pull-id.json`, `invalid/pull-id-zero.json`.

No body, code or field of an existing answer changes.

## Hub

- Migration `20261231054500_core_pull_task_pull_id` adds the nullable column `hub.core_pull_task.pull_id` with a check: at least 1 and only for a creation or adoption.
  No row changes.
- `agent_hub.pulls.tasks.link_operation` keeps the ID with the row of a creation or adoption.
- `agent_hub.automerge.admins.creation_counts` decides at each decision whether such a row counts for the present pull request of its number.
  - It counts by the ID where the mirror holds the pull request (`hub.gh_pull`), and never where the IDs differ.
  - Without an ID to compare it counts only if the hub received the end of the operation (`hub.operation.finished_at`) no earlier than 60 seconds before GitHub created the present pull request.
  - Two gaps stay, no worse than before: an end reported late still counts for a replacement opened before the report arrived, with or without an ID while the mirror has no row of the pull request; and until the next read of the repository moves `hub.core_repo.github_id`, the mirror's row of the old pull request matches the old ID (ADR-695, addendum of 2026-12-31).
  - Without the reader's row of the pull request it does not count.
  - `admins.CORE` and every writing row of `agent_hub.automerge.owners` read it.

## Roll-out

Either side may be updated first.

- An older hub refuses `pull.id` at `/pull` (an unknown field).
  A newer runner then sends the row once more without it (`agent_runner.contexts.prlinks.send`), so the row is stored as before.
- An older runner sends no `pull.id`; the newer hub decides its rows by the times.
- The hub's `MINIMUM` and the runner raises stay as they are.
