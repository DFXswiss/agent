# PULL-RECORDS-REVIEW – the review record of a pull request, stored in addition to the comment

The concept is [pull request records](../../docs/platform/pull-request-records.md), step "Records in addition".

Additive contract change (ADR-027 section 3) behind the feature switch `pull_records` (`src/agent_hub/features.json`, off).
While the switch is off the hub stores no record, the two new routes answer as unknown routes, and every existing answer stays as it was.

## Added

- Contract: `ops/objects.json`
  - Added: the optional parameter `record` of `review.verdict` (`$defs/review_record`): `{run, passes, models, findings:[{class, harm?, reopens?}]}`.
  - The parameters stay sealed for the hub; the device names the same facts in clear in the registration.
- Contract: `api/device-operations.request.json`
  - Added: `review_record` of a registration that passed the local checks: `{repo, number, head_sha, run, passes, models, findings}`, sent only towards a hub with `limits.api` 11 or more.
- Contract: `api/device-operations.response.json`
  - Added: `review_record` `{accepted: true}` of an accepted registration that stored the record, and `{refused: <reason>}` of a rejection by check H3f.
  - The reasons: `not_core`, `review_facts`, `findings_limit`, `harm_missing`, `finding`, `not_kept`, `stale_head`, `not_reviewer`, `review_recorded`, `open_todos_limit`, `replayed`; the code is `params_invalid`.
- Contract: `api/pull.response.json`, `api/objects.json`
  - Added: `counts` (`$defs/pull_record_counts`: `open_blockers`, `todos_left`, `contained_open_todos`, `agreement:{agreed, differed}`) and `head_records` (at most seven `$defs/pull_record`), only while the switch is on.
- Contract: `api/pull-records.request.json`, `api/pull-records.response.json`
  - Added: `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/records` (read resource `org.pull_records`): `{records:[pull_record], next}`, newest first, 50 a page, `before` the `next` of the page before (`<time>,<id>`).
- Contract: `api/pull-record-findings.request.json`, `api/pull-record-findings.response.json`
  - Added: `GET /v1/orgs/{org}/records/{record}/findings` (read resource `org.pull_record_findings`): `{record, findings:[pull_finding]}`, at most 50 by position.
- Contract: `api/INDEX.json`
  - Added: the two endpoints above, owner `PULL-RECORDS`.
- Contract: `audit/read.org.pull_records.json`, `audit/read.org.pull_record_findings.json`, `enums/audit-actions.json`
  - Added: the audit actions `read.org.pull_records` and `read.org.pull_record_findings`.

No field of an existing answer changes while the switch is off.

## Hub

- Check H3f of the registration (`agent_hub.operations.review_records`) checks the facts and stores the record in the accepting transaction (`agent_hub.records.store.insert_record`).
- Both routes are members only, also for a public repository; a record of another organization is `404 not_found`.
- Migration `20261223190000_pull_record_agreement` adds the counts of the comparison of record and comment to `hub.core_pull`.

## Fixtures

- `api/device-operations.request/valid/review-record.json`, `invalid/review-record-without-run.json`, `invalid/review-record-nine-lanes.json`.
- `api/device-operations.response/valid/review-record-accepted.json`, `valid/review-record-refused.json`, `invalid/review-record-refused-unknown.json`.
- `api/pull.response/valid/with-records.json`, `invalid/records-without-agreement.json`.
- `api/pull-records.request/valid/first.json`, `valid/before.json`, `invalid/before-without-id.json`, `invalid/extra-field.json`.
- `api/pull-records.response/valid/basic.json`, `valid/more.json`, `invalid/unknown-kind.json`, `invalid/missing-next.json`.
- `api/pull-record-findings.request/valid/empty.json`, `invalid/extra-field.json`.
- `api/pull-record-findings.response/valid/basic.json`, `invalid/unknown-harm.json`, `invalid/missing-record.json`.
- `audit/read.org.pull_records/valid/basic.json`, `invalid/extra-field.json`, and the same for `read.org.pull_record_findings`.
