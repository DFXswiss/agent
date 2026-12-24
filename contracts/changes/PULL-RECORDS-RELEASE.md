# PULL-RECORDS-RELEASE – the release record of a pull request

The concept is [pull request records](../../docs/platform/pull-request-records.md), section "How a release is recorded".

Additive contract change (ADR-027 section 3) behind the feature switches `pull_records` and `pull_records_release` (`src/agent_hub/features.json`); while `records_decide` is on as well, the record alone counts and the comment is not posted.
While either switch is off the hub publishes `limits.release_record` false, a device names no release record, and every existing answer stays as it was.

## Added

- Contract: `ops/objects.json`
  - Added: the optional parameter `release_record` of `github.comment` (`$defs/release_record`): `{head_sha, type: release_review|security_review, outcome: pass|fail, findings}`, findings 0 to 1000.
  - The parameters stay sealed for the hub; the device names the same facts in clear in the registration.
  - Added: the optional field `release_record` of the result of `github.comment`: `{accepted: true, posted}`, or `{refused, message}` when the comment was posted without a stored record.
  - Changed, additively: a result of `github.comment` that names `release_record` `{accepted: true, posted: false}` alone needs no `comment_id` and no `url`, because nothing was posted; every other result keeps both.
- Contract: `api/device-state.response.json`
  - Added: `limits.release_record`, true exactly while the hub's switches `pull_records` and `pull_records_release` are on.
- Contract: `api/config.response.json`
  - Added: `features.pull_records_release`, the switch of the release record beside `pull_records`.
- Contract: `api/device-operations.request.json`
  - Added: `release_record` of a `github.comment` that passed the local checks: `{repo, number, head_sha, type, outcome, findings}`, sent only while the hub publishes `limits.release_record` true.
- Contract: `api/device-operations.response.json`
  - Added: `release_record` of an accepted registration: `{accepted: true, post}` when it stored the record (`post` false while `records_decide` and `pull_records_release` are on), `{refused: not_core|not_kept}` when it stored none and the comment is posted (`not_kept` only while the record does not count alone).
  - Added: `release_record` `{refused: <reason>}` of a rejection by check H3f (release), with the code `params_invalid`: `release_facts`, `not_synced`, `not_release`, `stale_head`, `not_preparer`, `release_recorded`.
  - `not_synced` takes the place of `not_kept` while the record alone counts: a listed coordinated core repository whose pull request the hub keeps no row of yet; nothing is stored or posted, and the session repeats the comment once the hub has read the pull request.
  - A repetition answers exactly what the registration answered.
- Contract: `audit/operation.accepted.json`, `audit/operation.rejected.json`
  - Added: the optional detail `release_record`, what check H3f (release) decided: `accepted`, `alone`, `not_core` or `not_kept` on an accepted row, the reason of a rejection on a rejected row.
- Contract: `api/objects.json`, `api/pull.response.json`
  - Added: the optional field `release` of `$defs/pull_record` (`{type, outcome, findings, base}`, null for every kind but `release`); `head_records` holds at most eight records (seven before), the release record of each type beside the others.

No field of an existing answer changes while either switch is off.

## Hub

- Check H3f (release) of the registration (`agent_hub.operations.release_records`) checks the facts and stores the record in the accepting transaction (`agent_hub.records.store.insert_record`).
- Only a session whose task links the pull request records it, only for a release pull request (`hub.core_pull.release`) of a listed, coordinated core repository, only at the head the hub keeps, one record per type and head.
- The record's base is the base branch the hub keeps for the pull request.
- Migration `20261223201500_pull_record_release` adds the four facts to `hub.pull_record` and the unique index `pull_record_release`.

## Fixtures

- `api/device-operations.request/valid/release-record.json`.
- `api/device-operations.response/valid/release-record-alone.json`, `valid/release-record-refused.json`, `valid/release-record-not-synced.json`, `invalid/release-record-accepted-without-post.json`.
- `ops/github.comment.params/valid/release-record.json`, `invalid/release-record-type-unknown.json`.
- `ops/github.comment.result/valid/release-record-alone.json`, `valid/release-record-posted.json`, `invalid/release-record-posted-without-comment.json`.
- `audit/operation.accepted/valid/release-record.json`; `audit/operation.rejected/valid/release-record.json`, `valid/release-record-not-synced.json`, `invalid/release-record-alone.json`.
