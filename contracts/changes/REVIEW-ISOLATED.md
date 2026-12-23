# REVIEW-ISOLATED: Review 2 in an isolated review task (ADR-1882 as amended on 2026-12-23)

Feature switch `review_isolated` (`GET /v1/config` names it in `features.review_isolated`); no route of the hub is behind it.

## Audit

- `pr.review_isolated {review_id, step, reason?, access?, outcome?, number, model}`: the hub ordered, started, refused or ended an isolated review.
- `task.create` takes the origin `hub` for the isolated review task the hub captures.

## The hand-over of the record

- The isolated task never posts on GitHub: its `github.comment` of the A38 Review 2 is refused `params_invalid`, and the hub keeps the facts its `review_once` names (defects, `blocks_merge`) after it verified the head and the model of the isolated task's reviewer session (KONZEPT E-80); audit step `handed`.
- `GET /v1/device/tasks/{task}` adds `handed_reviews: [{head_sha, model_id}]`: the records handed over to that task; absent from an older hub, which a device reads as none.
- The runner's E-80 pre-check of `github.comment` (`agent_runner.github.a38_models`) accepts such a model only for exactly that head (runner raise `PR-2221`); the hub accepts the parent's registration only with exactly the kept facts, else `params_invalid`.
- The A38 guard's author rule is unchanged: the pull request's own task posts the record under the author's identity.

## Notices

No new kind: the prompt of an isolated review task and the notices to the parent's session travel as notices of the kind `pull`, so every runner of ADR-1316 P4 hands them unchanged; their outcome is taken by `agent_hub.reviewisolated.notices`.

## Compatibility

The table `hub.review_isolated` is new and additive; an older hub never reads it.
One runner change (the pre-check above, raise file `PR-2221`); a runner before it refuses the parent's post in its own pre-check, so nothing is posted unchecked.
No guest change.
