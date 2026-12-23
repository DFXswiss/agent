# REVIEW-ISOLATED: Review 2 in an isolated review task (ADR-1882 as amended on 2026-12-23)

Feature switch `review_isolated` (`GET /v1/config` names it in `features.review_isolated`); no route of the hub is behind it.

## Audit

- `pr.review_isolated {review_id, step, reason?, access?, outcome?, number, model}`: the hub ordered, started, refused or ended an isolated review.
- `task.create` takes the origin `hub` for the isolated review task the hub captures.

## The read reach of the isolated task

- The isolated task's profile `review_isolated` (`task.agent_profile`) has the read reach `task`; every session of the task inherits it, the reviewer included, so the runner refuses the reads of any other task and of the workgroup.
- `GET /v1/device/tasks/{task}` and `GET /v1/device/workgroups/{wg}/tasks` take the optional query parameter `session`, the reading session, which a runner since the raise `PR-2221` names.
  For a session of an isolated review task the hub answers any other task `404 not_found` and the task list `403 forbidden` with `detail.reason` `reach` (a new value of the common reason enum); every other session reads as before, and a request without `session` as well.

## The hand-over of the record

- The isolated task never posts on GitHub: its `github.comment` of the A38 Review 2 is refused `params_invalid`, and the hub keeps the facts its `review_once` names (defects, `blocks_merge`, `record_digest`) after it verified the head and the model of the isolated task's reviewer session (KONZEPT E-80); audit step `handed`.
- `review_once` of `POST /v1/device/operations` takes the optional `record_digest` (`^[0-9a-f]{64}$` or null): the SHA-256 of the record's body without the white space around it, named by a runner only to a hub of `limits.api` 10 (`limits.api` of `GET /v1/device/state` is now 10).
  The hub keeps the digest, never the text (KONZEPT E-67); a hand-over without a digest is refused and nothing is kept.
- `GET /v1/device/tasks/{task}` adds `handed_reviews: [{head_sha, model_id}]`: the records handed over to that task; absent from an older hub, which a device reads as none.
- The runner's E-80 pre-check of `github.comment` (`agent_runner.github.a38_models`) accepts such a model only for exactly that head (runner raise `PR-2221`); the hub accepts the parent's registration only with exactly the kept facts and digest, else `params_invalid`, so the same numbers with another text are refused.
- The A38 guard's author rule is unchanged: the pull request's own task posts the record under the author's identity.

## Notices

No new kind: the prompt of an isolated review task and the notices to the parent's session travel as notices of the kind `pull`, so every runner of ADR-1316 P4 hands them unchanged; their outcome is taken by `agent_hub.reviewisolated.notices`.

## Compatibility

The table `hub.review_isolated` is new and additive; an older hub never reads it.
One runner change (the pre-check above, the digest and the reading session, raise file `PR-2221`); a runner before it refuses the parent's post in its own pre-check, so nothing is posted unchecked, and its hand-over names no digest, so the hub keeps nothing.
A runner of the change towards an older hub names neither `record_digest` (below `limits.api` 10) nor, against an older hub's contract, anything the hub refuses: the hub of this change is deployed before the raised runner.
No guest change.
