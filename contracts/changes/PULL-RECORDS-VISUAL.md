# PULL-RECORDS-VISUAL – the visual review of screenshot baselines as a record

The concept is [pull request records](../../docs/platform/pull-request-records.md), section "The visual review as a record".

Additive contract change (ADR-027 section 3) behind the kind's own feature switch `pull_records_visual_review` together with `pull_records` and `records_decide` (`src/agent_hub/features.json`).
The record is stored only while `pull_records` and `pull_records_visual_review` are on; it decides only while `records_decide` and `pull_records_visual_review` are on.
While a pair is off the hub does that part as before: it stores no visual review record, ignores the new fields, and every existing answer stays as it was.

## Added

- Contract: `ops/objects.json`
  - Added: the optional parameter `visual` of `review.verdict` (`$defs/visual_review`): `{base_sha, defects, files:[{status, path, sha, previous?}]}`, never beside `record`.
  - As strict as the runner's check: `previous` exactly for the status `renamed`, no entry twice; a path named twice (also as the earlier path of a rename) is refused by the runner, which the schema cannot express.
  - The outcome of the verdict is the result of the visual review: `passed` is approved without a defect, `rejected` names at least one.
  - The parameters stay sealed for the hub; the device names the clear facts in the registration.
  - Added: `decides: true` in the accepted `review_record` of the result of `review.verdict`: the record alone counts, and no visual review comment is posted.
- Contract: `api/device-operations.request.json`
  - Added: `visual_record` of a registration of `review.verdict` that names `visual`: `{repo, number, head_sha, base_sha, result, defects, files, digest}`, with `files` the number of changed baselines and `digest` their SHA-256 (`agent_cli.a38_visual.files_digest`); the paths stay sealed.
  - Added: `visual_comment` of a registration of `github.comment` whose text is a visual review comment: `{repo, number}`.
  - Both are sent only towards a hub with `limits.api` 13 or more.
- Contract: `api/device-operations.response.json`
  - Added: `decides: true` in the accepted `review_record`, while the switches `records_decide` and `pull_records_visual_review` are on.
  - Added: the reasons `visual_facts` and `visual_recorded` of a rejection by check H3f.
- Contract: `api/device-state.response.json`
  - Changed: the description of `limits.api`, now 13.
- Contract: `api/config.response.json`
  - Added: the published feature `pull_records_visual_review`.
- Contract: `api/objects.json`
  - Added: the optional `visual` of `$defs/pull_record`: `{base_sha, result, defects, files, digest}` for the kind `visual_review`, null for every other kind.
- Contract: `audit/operation.accepted.json`, `audit/operation.rejected.json`
  - Added: `decides` to the detail `review_record` of an accepted row, `visual_facts` and `visual_recorded` to that of a rejected row.

No field of an existing answer changes while the switches are off.

## Hub

- Check H3f of the registration (`agent_hub.operations.review_records`) checks the visual facts and stores the record in the accepting transaction (`agent_hub.records.store.insert_visual`), which also moves `hub.core_pull.changed_at`, so the kept facts of the head are built again.
- With `records_decide` and `pull_records_visual_review` on, a registration of `github.comment` with `visual_comment` on a listed coordinated core repository is rejected with `visual_recorded`: the record decides and the comment is not posted.
- With `records_decide` and `pull_records_visual_review` on, the visual baseline carry of ADR-1525 reads the records (`agent_hub.automerge.visual_carry`, the fact `visual_carried`, `agent_hub.automerge.review_columns`).
- Migration `20261223202000_pull_record_visual` adds the five clear columns of the kind to `hub.pull_record`.

## Runner

- The runner version rises by one raise file, `runner_raises/PR-2353.json` of both packages, kind `rule` (ADR-1299, amendment of 2026-12-22): an older runner refuses the parameter `visual` of `review.verdict`, names neither `visual_record` nor `visual_comment` and does not read the answer `decides`; `MINIMUM` stays as it is (ADR-1932).

## Fixtures

- `api/device-operations.request/valid/visual-record.json`, `valid/visual-comment.json`, `invalid/visual-record-result-unknown.json`, `invalid/visual-record-with-paths.json`, `invalid/visual-comment-extra-field.json`.
- `api/device-operations.response/valid/visual-record-decides.json`, `valid/visual-comment-refused.json`, `invalid/visual-record-decides-false.json`.
- `ops/review.verdict.params/valid/with-visual.json`, `invalid/visual-without-files.json`, `invalid/visual-defects-above-bound.json`, `invalid/visual-previous-without-rename.json`, `invalid/visual-rename-without-previous.json`, `invalid/visual-repeated-file.json`.
- `ops/review.verdict.result/valid/visual-decides.json`.
- `audit/operation.accepted/valid/visual-record-decides.json`; `audit/operation.rejected/valid/visual-comment.json`.
- `api/pull-records.response/valid/visual.json`, `invalid/visual-unknown-result.json`.
