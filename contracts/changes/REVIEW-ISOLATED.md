# REVIEW-ISOLATED: Review 2 in an isolated review task (ADR-1882 as amended on 2026-12-23)

Feature switch `review_isolated` (`GET /v1/config` names it in `features.review_isolated`).

## Routes (03-api.md §4.15b)

- `GET /v1/orgs/{org}/review-consent` (`org:member`, read resource `org.review_consent`): the caller's own consent per family, whether the caller holds a record of it, and the number of standing consents of the organization.
- `PUT /v1/orgs/{org}/review-consent` (`org:member`): body `{family, given}`; `409 conflict` with `detail.reason` `no_record` for `given` true without a primary record of the family.

## Audit

- `org.review_consent {family, step}`: the person gave or revoked the own consent.
- `pr.review_isolated {review_id, step, reason?, access?, outcome?, number, model}`: the hub ordered, started, refused or ended an isolated review.
- `task.create` takes the origin `hub` for the isolated review task the hub captures.

## Notices

No new kind: the prompt of an isolated review task and the notices to the parent's session travel as notices of the kind `pull`, so every runner of ADR-1316 P4 hands them unchanged; their outcome is taken by `agent_hub.reviewisolated.notices`.

## Compatibility

The tables `hub.review_isolated` and `hub.review_consent` are new and additive; an older hub never reads them.
No runner or guest change.
