# PULL-RECORDS-REVIEW – the review record of a pull request, stored in addition to the comment

The concept is [pull request records](../../docs/platform/pull-request-records.md), step "Records in addition".

Additive contract change (ADR-027 section 3) behind the feature switch `pull_records` (`src/agent_hub/features.json`, off).
While the switch is off the hub stores no record, the two new routes answer as unknown routes, and every existing answer stays as it was.

## Added

- Contract: `ops/objects.json`
  - Added: the optional parameter `record` of `review.verdict` (`$defs/review_record`): `{run, passes, models, findings:[{class, harm?, reopens?}]}`.
  - The parameters stay sealed for the hub; the device names the same facts in clear in the registration.
  - Added: the optional field `review_record` of the result of `review.verdict` (`$defs/result_review_verdict`): `{accepted: true}`, or `{refused, message}` when the verdict was accepted without a stored record.
- Contract: `api/device-operations.request.json`
  - Added: `review_record` of a registration that passed the local checks: `{repo, number, head_sha, run, passes, models, findings}`, sent only towards a hub with `limits.api` 12 or more.
- Contract: `api/device-operations.response.json`
  - Added: `review_record` of an accepted registration: `{accepted: true}` when it stored the record, `{refused: not_core|not_kept}` when it stored none and the verdict stands.
  - Added: `review_record` `{refused: <reason>}` of a rejection by check H3f, with the code `params_invalid`.
  - The reasons of a rejection: `review_facts`, `findings_limit`, `harm_missing`, `finding`, `stale_head`, `not_reviewer`, `review_recorded`, `open_todos_limit`.
  - Changed (#2408): `finding` also refuses a to-do a finding names to open again that has no responsible task, belongs to another task or is not done.
  - Added (2026-12-29): the reason `no_change_yet` of a rejection, for a head that changes no file against its base.
  - Added (#4405): `other_task`, `head_not_seen` and what the answer names beside a reason ([REVIEW-RECORD-NOT-STRICTER](REVIEW-RECORD-NOT-STRICTER.md)).
  - A repetition answers exactly what the registration answered.
- Contract: `audit/operation.accepted.json`, `audit/operation.rejected.json`
  - Added: the optional detail `review_record`, what check H3f decided: `accepted`, `not_core` or `not_kept` on an accepted row, the reason of a rejection on a rejected row.
  - It is absent on every other row.
- Contract: `api/pull.response.json`, `api/objects.json`
  - Added: `counts` (`$defs/pull_record_counts`: `open_blockers`, `todos_left`, `contained_open_todos`, `agreement:{agreed, differed}`) and `head_records` (at most seven `$defs/pull_record`), only while the switch is on.
- Contract: `api/pull-records.request.json`, `api/pull-records.response.json`
  - Added: `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/records` (read resource `org.pull_records`): `{records:[pull_record], next}`, newest first, 50 a page, `before` the `next` of the page before (`<time>,<id>`, the time with microseconds, `YYYY-MM-DDTHH:MM:SS.ffffffZ`).
- Contract: `api/pull-record-findings.request.json`, `api/pull-record-findings.response.json`
  - Added: `GET /v1/orgs/{org}/records/{record}/findings` (read resource `org.pull_record_findings`): `{record, findings:[pull_finding]}`, at most 50 by position.
- Contract: `api/INDEX.json`
  - Added: the two endpoints above, owner `PULL-RECORDS`.
- Contract: `audit/read.org.pull_records.json`, `audit/read.org.pull_record_findings.json`, `enums/audit-actions.json`
  - Added: the audit actions `read.org.pull_records` and `read.org.pull_record_findings`.

No field of an existing answer changes while the switch is off.

## Hub

- Check H3f of the registration (`agent_hub.operations.review_records`) checks the facts and stores the record in the accepting transaction (`agent_hub.records.store.insert_record`).
- An accepted record writes the record, its findings, the counts and the agreement counters.
- While the switch `records_decide` is on, the record decides in the same transaction (`agent_hub.records.store.decide_review`, DFXswiss/agent#2296): it writes the row of `hub.core_review` with the record as its source and the review columns of `hub.core_pull`, and the frame `pulls` goes out after the commit when they changed; no answer field changes.
- While `records_decide` is off, the review comment alone keeps writing `hub.core_review` and the review columns of `hub.core_pull`.
- The counts and records at the head in `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` are those of the `head_sha` of the same answer.
- `reviews` of that answer, and the reviewed head and the findings of the coordinator's Review 1 scope, name review comments only (rows of `hub.core_review` with a comment ID): a row whose source is a review record is never one of them.
- H3f refuses after the dedupe slot: the same verdict repeated under a new operation ID is a `duplicate`.
- A repository that is no listed core repository and a pull request without a kept row refuse nothing: the verdict is accepted; in the first case the review stays a comment, in the second the session rules say what follows (DFXswiss/agent#2364).
- Both routes are members only, also for a public repository; a record of another organization is `404 not_found`.
- Migration `20261223190000_pull_record_agreement` adds the counts of the comparison of record and comment to `hub.core_pull`.

## Fixtures

- `api/device-operations.request/valid/review-record.json`, `invalid/review-record-without-run.json`, `invalid/review-record-nine-lanes.json`.
- `api/device-operations.response/valid/review-record-accepted.json`, `valid/review-record-refused.json`, `valid/review-record-not-core.json`, `invalid/review-record-refused-unknown.json`, `invalid/review-record-accepted-refusing-reason.json`, `invalid/review-record-rejected-not-core.json`.
- `ops/review.verdict.params/valid/with-record.json`, `invalid/record-class-unknown.json`, `invalid/record-nine-lanes.json`.
- `ops/review.verdict.result/valid/record-stored.json`, `valid/record-not-core.json`, `invalid/record-refused-without-message.json`.
- `audit/operation.accepted/valid/review-record.json`, `invalid/review-record-refusing-reason.json`; `audit/operation.rejected/valid/review-record.json`, `invalid/review-record-accepted.json`.
- `api/pull.response/valid/with-records.json`, `invalid/records-without-agreement.json`.
- `api/pull-records.request/valid/first.json`, `valid/before.json`, `invalid/before-without-id.json`, `invalid/before-milliseconds.json`, `invalid/extra-field.json`.
- `api/pull-records.response/valid/basic.json`, `valid/more.json`, `invalid/unknown-kind.json`, `invalid/missing-next.json`.
- `api/pull-record-findings.request/valid/empty.json`, `invalid/extra-field.json`.
- `api/pull-record-findings.response/valid/basic.json`, `invalid/unknown-harm.json`, `invalid/missing-record.json`.
- `audit/read.org.pull_records/valid/basic.json`, `invalid/extra-field.json`, and the same for `read.org.pull_record_findings`.
