# RELEASE-REVIEWS – a person starts the reviews of a release

Additive changes (ADR-027 section 3), except the narrower acceptance of a release record named below.
pull-request-records.md ("How a release is recorded"), 02-data-model.md section 2.5, 03-api.md sections 4.6 and 6.1.

- New read `GET /v1/orgs/{org}/release-reviews?repo=&number=` (`org:member`, `api/org-release-reviews.*`): the state of the release review and the security review of a release pull request `staging` -> `main` at its present head, and what the next start of each reviews.
  A result is the one that decides for the commit, also of another release pull request with the same head.
  `builds_on.task_id` is null for a caller who neither reads the workgroup of that review nor may start one.
- `api/tasks-create.request.json`: optional `release_review {repo, number, type, head_sha, base_sha, from_sha, builds_on}`.
  The new task is that review.
  Only a person with a live grant to merge the repository into `main` in the workgroup starts one; since [ADR-4749-hub-repairs.md](ADR-4749-hub-repairs.md) their agent with full access does so too.
  It takes no `modes` and no `todos`, and no named `handling` `orchestrator`; without `handling` one session handles it, whatever the organization preselects.
  Its refusals: `403 forbidden` `no_grant`; `409 conflict` `not_open`, `stale_head` (the head moved), `stale_base` (only `base_sha`, `from_sha` or `builds_on` moved), `exists`, `records_off`.
- A pull request of a fork is no release, whatever its branch is called: the read is `404 not_found`, the start `409 conflict` (`not_open`).
- `409 conflict` with the reason `release_review_running` for a prompt into the task of a running review (`POST /v1/tasks/{task}/prompts`, `POST /v1/events`), for a `whiteboard.entry`, `whiteboard.edit` or `task.todo` event that names it, and for switching a working mode on; a terminal of its sessions only reads.
  The same holds for a review another start replaced until a job of the hub has closed its task, within half a minute.
- `api/device-operations.response.json` and `audit/operation.rejected.json`: the refusal of `release_record` takes `not_started` and `record_required`.
  A release record is stored only as the result of a review a person started; before, every task with a link of the pull request could give one, and also for a release into another branch.
  Every `github.comment` of the task of a started review is stored as its result or refused, so `{accepted: true, post: false}` also while `records_decide` is off, and a refusal also where the registration names no `release_record`.
  `not_preparer` stays for the repetition of a registration an earlier hub decided.
  The dedupe slot decides none of these comments: the same text may be the result of two reviews.
- `ops/objects.json`, `api/device-operations.response.json`: the descriptions of `release_record` name the review a person started; no form changes, and no guest contract refers to them.
- New audit actions `pr.release_review_run` (`started`, `passed`, `failed`, `ended`) and `read.org.release_reviews`.

Rollout: hub migration `20261226105959_release_review_run` before the hub; no runner and no guest changes.
A runner reads a reason it does not know in general words, and a refusal it did not ask for as every refusal.
The previous hub code cannot store a release record after the migration (its header says how it fails); everything else works on it.
A web client of an older hub gets `404 not_found` for the read and shows no buttons.
