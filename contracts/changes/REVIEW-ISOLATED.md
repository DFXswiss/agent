# REVIEW-ISOLATED: Review 2 in an isolated review task (ADR-1882 as amended on 2026-12-23)

Feature switch `review_isolated` (`GET /v1/config` names it in `features.review_isolated`); no route of the hub is behind it.

## Audit

- `pr.review_isolated {review_id, step, reason?, access?, outcome?, number, model}`: the hub ordered, started, refused or ended an isolated review.
- `task.create` takes the origin `hub` for the isolated review task the hub captures.

## Notices

No new kind: the prompt of an isolated review task and the notices to the parent's session travel as notices of the kind `pull`, so every runner of ADR-1316 P4 hands them unchanged; their outcome is taken by `agent_hub.reviewisolated.notices`.

## Compatibility

The table `hub.review_isolated` is new and additive; an older hub never reads it.
No runner or guest change.
