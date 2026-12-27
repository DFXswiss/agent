# PULL-REVIEW-CARRY – a review stays valid when the new head only takes the base branch in

The decision is [ADR-2930](../../docs/platform/adr/2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md).

Additive contract change (ADR-027 section 3); no new switch.
The fields stand in answers the existing switch `pull_records` opens, and the hub carries a review over only while the review records decide (`records_decide`).
It holds for every repository whose reviews are records, inside and outside the core list; `review_carry` stands only in the answer of a core pull request, and `review.carried` in both.

## Added

- Contract: `api/objects.json`
  - Added: the optional `carried` of `review` in `$defs/pull_record`: `{record_id, head_sha, proof}` of a review carried over to a later head - the record of the review, the head that was reviewed and what proved it (`patch`: every file has the same patch; `lists`: a list of test runs or response times holds both sides as well).
    It is null for a review of the head itself and absent from a hub before this change.
  - A record carried over has the kind `review`, no finding and the time of the carry; a client that does not know `carried` shows it as a review of the head.
- Contract: `api/pull.response.json`
  - Added: the optional `review_carry`: at most one `{run, reviewed_head, record_id, proof, reason, at}` per run, the hub's comparison of the head with the head its newest review names; exactly one of `proof` and `reason` is set.
    `reason` is why the review lapsed: `own_commit`, `other_branch`, `too_many`, `own_change`, `too_large`, `unreadable` or `retargeted`.

No field of an existing answer changes.

## Hub

- Migration `20261226150000_review_carry` adds the kind `carried_review` with the columns `carried_from`, `carried_head` and `carried_proof` to `hub.pull_record`, and the append-only table `hub.pull_record_comparison`.
- The comparison is made by the hub's reader outside every request (`agent_hub.pulls.review_carry`); the routes read its stored result by key.

## Web

- The page of a pull request says at a carried review which head was reviewed and why it still counts, and at a run without a review why the review of the earlier head lapsed.

## Fixtures

- `api/pull.response/valid/review-carried.json`, `valid/review-lapsed.json`, `invalid/review-carry-unknown-reason.json`.
