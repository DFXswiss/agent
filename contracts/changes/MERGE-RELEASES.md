# MERGE-RELEASES – an admin releases one pull request or one task to merge after Review 1

Contract change of the amendment of 2026-12-30 of [ADR-1153](../../docs/platform/adr/1153-a-merge-never-waives-review-2-or-its-fixes.md) (ADR-027 section 3): what the setting `review1` says for a repository and base, an admin says for one pull request or for one task.
No feature switch.

## Added

- Contract: `api/org-pull-merge-release.request.json`, `api/org-pull-merge-release.response.json`
  - Added: `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/merge-release` (`org:member`, read resource `org.pull_merge_release`): `{repo, number, base, merge_after, set_by, set_at, task, level, releasable}`
- Contract: `api/org-pull-merge-release-put.request.json`, `api/org-pull-merge-release-put.response.json`
  - Added: `PUT` of the same path (`org:admin`, never a session): `{merge_after}`, `review1` or `inherit` → the answer of `GET`; `409 conflict` with the reason `not_core`, `release_pull` or `release_base`, or `pull_unread` while the hub holds no node ID of the pull request yet
- Contract: `api/task-merge-release.request.json`, `api/task-merge-release.response.json`
  - Added: `GET /v1/tasks/{task}/merge-release` (`task:read`, read resource `task.merge_release`): `{task_id, merge_after, set_by, set_at}`
- Contract: `api/task-merge-release-put.request.json`, `api/task-merge-release-put.response.json`
  - Added: `PUT` of the same path (`org:admin`, never a session): `{merge_after}` → the answer of `GET`
- Contract: `api/objects.json`
  - Added: `merge_release_pull` and `merge_release_task`, the two answers
- Contract: `api/INDEX.json`
  - Added: the four endpoints above, owner `ADR-1153`
- Contract: `audit/pr.merge_release.json`, `audit/task.merge_release.json`, `audit/read.org.pull_merge_release.json`, `audit/read.task.merge_release.json`, `enums/audit-actions.json`
  - Added: the audit actions `pr.merge_release` (the repository, the number, the base and the value before and after) and `task.merge_release` (the value before and after), and the two reads

## Changed

- Contract: `common.json` (`$defs/error`)
  - Added: the reasons `not_core`, `release_pull` and `pull_unread` of `conflict`; `release_base` is also one of `PUT …/merge-release`.
- Contract: `api/device-core-reviews.response.json`
  - `review2_follows` keeps its form; it is also true for a pull request that an admin released, itself or through a task that created or adopted it.
  - A runner needs no update: it asks per pull request since hub API 16.
- Contract: `api/device-state.response.json`
  - `limits.review2_after` keeps its form and its content: it names the setting's pairs alone, and an older runner that knows only them holds a released pull request on Review 2.

- Behaviour: merge requests have the further reason `review_rule_changed` ([HUB-MERGE-REQUESTS](HUB-MERGE-REQUESTS.md)), and a merge condition names the release its stored decision was taken with.

## Fixtures

- `api/org-pull-merge-release.request/`, `api/task-merge-release.request/`: `valid/empty.json`, `invalid/extra-field.json`.
- `api/org-pull-merge-release.response/`, `api/org-pull-merge-release-put.response/`: `valid/released.json`, `valid/by-task.json`, `invalid/asks-for-both.json`, `invalid/missing-level.json`.
- `api/org-pull-merge-release-put.request/`, `api/task-merge-release-put.request/`: `valid/release.json`, `valid/take-back.json`, `invalid/both.json`, `invalid/missing-merge-after.json`.
- `api/task-merge-release.response/`, `api/task-merge-release-put.response/`: `valid/released.json`, `valid/untouched.json`, `invalid/missing-set-by.json`.
- `audit/pr.merge_release/`, `audit/task.merge_release/`: `valid/basic.json`, `invalid/extra-field.json`, `invalid/missing-before.json`.
- `audit/read.org.pull_merge_release/`, `audit/read.task.merge_release/`: `valid/basic.json`, `invalid/extra-field.json`.
