# PULL-RECORDS-ALL-REPOSITORIES – the records of the pull requests outside the core repositories

The concept is [pull request records](../../docs/platform/pull-request-records.md), step "All other repositories" of "Order of the work".

Additive contract change (ADR-027 section 3) behind the feature switch `pull_records_all_repositories` (`src/agent_hub/features.json`, off), which acts only together with `pull_records`.
While the switch is off the hub answers no new field, ignores a new field of a device, and every existing answer stays as it was.
This step lands in two pull requests, the second being #2399 (the prompts of the sessions); the owner decided that it goes first without the hub's own access to those repositories, whose own way follows later behind a switch of its own.

## Added

- Contract: `api/config.response.json`
  - Added: the switch `pull_records_all_repositories` in `features`.
- Contract: `api/device-core-repos.response.json`
  - Added: `all_repositories` (`true`), present only while both switches are on: the device then names the head of a pull request it creates, pushes to or rebases also outside the listed repositories.
- Contract: `api/device-pr-involvement-post.request.json`
  - Added: `pull.head_sha`, only for the roles `created`, `adopted`, `pushed` and `rebased`; another role is `400 request_invalid` at `/pull/head_sha`.
  - With it the device names a pull request outside the listed repositories, of any organization; the hub keeps its row of `hub.pull_record_pull` for a repository the session's organization does not list.
- Contract: `api/pull-records.response.json`, `api/objects.json`
  - Added: `pull` (`$defs/pull_record_pull`) on the first page of the records of a pull request outside the core repositories: `owner/name` in lower case, number, head, task, counts and times.
  - Added: `head_records` on the same first page, always together with `pull`: the review record of each run and the newest record of every other kind at the row's head, at most 7, whatever page of the history holds them.
  - Fixtures: `api/pull-records.response/valid/outside.json`, `invalid/pull-without-head-records.json`.
  - `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/records` and `…/todos` answer such a pull request while the switch is on; off they answer as for an unknown pull request.
- Contract: `api/task-todo-done.request.json`, `ops/objects.json` (`params_task_todo_done`)
  - Added: a to-do is also done by a pull request of a repository the organization does not list at all, when its row names the to-do's task and the named head; else `404 not_found` with the reason `pull` or `409 conflict` with the reason `head`.
  - Off, such a pull request is `404 not_found` with the reason `repo`, as before.
- Contract: `api/device-operations.response.json` (`review_record`), `ops/objects.json` (`review.verdict` result)
  - Changed (#2434): a `review.verdict` of such a pull request without a row, or from a session of another task than the row's, is accepted with `review_record` `{refused: not_core}`, no longer `not_kept` or `rejected` `not_reviewer`; the review stays a comment.
  - `stale_head` stays a rejection there; the session rules say to give the verdict once more after a few minutes, at most twice in all, and then to keep the review a comment.
  - Changed (#4405): another task's verdict is accepted with `{refused: other_task}`, `stale_head` follows a read of GitHub, and `head_not_seen` says that none decided the head ([REVIEW-RECORD-NOT-STRICTER](REVIEW-RECORD-NOT-STRICTER.md)).

No body, code or field of an existing answer changes while the switch is off.

## Hub

- Migration `20261223213000_pull_record_pull` adds `hub.pull_record_pull`, `pull_record.pull_id`, `task_todo_item.pull_id` and `task_todo_item.done_pull_id`, with their checks, indexes and history triggers.
- Check H3f decides a review of such a pull request against its row (`not_core` without a row or for another task, `stale_head`, `review_recorded`) and stores an accepted record with the row's counts in the same transaction.
- While `finding_classes` and `task_todos` are on, a `task_todo` finding of such a record opens or reopens a to-do of the row's task, on the path of a core repository (#2434): the row's task read by keys without a lock, held with the session's task in the order of their IDs, its facts read before the row, and a row that names another task when it is held is `503 unavailable` with `Retry-After`.
- With the switch off, check H3f sends exactly the statements it sent before, in the same order (#2434).
  With the switch on, H3f reads the repository with its listing in one statement in the place of each statement that read it before (`REPO_LISTED` for `REPO`, `RESPONSIBLE_LISTED` for `RESPONSIBLE_OF`).
  A listed repository so sends as many statements, in the same order, on the same index, and no statement of the outside path; the row's task is read only for a repository the organization does not list at all.
- Such a record decides nothing of Ready, CI or merge, and no frame `pulls` goes out.
- A repository the organization lists for the overview only keeps its review comments (`not_core`) and gets no row.
- All routes stay members only, also for a public repository.

## Roll-out

Update the hub first, then the runners.

- An older hub answers no `all_repositories`, so a runner names no head outside the listed repositories.
- A runner below the raise `runner_raises/PR-2360.json` names no head outside the listed repositories: the hub keeps no row of such a pull request, and its reviews stay comments without a record.
- The hub's `MINIMUM` stays as it is.
