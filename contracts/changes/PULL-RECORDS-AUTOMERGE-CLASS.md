# PULL-RECORDS-AUTOMERGE-CLASS – the auto-merge class a review confirms, kept in its review record

The concept is [pull request records](../../docs/platform/pull-request-records.md), sections "What a record is", "What follows a record instead of a comment" and "Shapes".

Additive contract change (ADR-027 section 3) behind the existing feature switch `pull_records` (`src/agent_hub/features.json`); no new switch.
While the switch is off the hub stores no record and ignores the field, and every existing answer stays as it was.
While `records_decide` is off, auto-merge reads the line `Auto-merge class confirmed: <class>` of the review comment as before; while it is on, it takes the class from the counted Review 1 and Review 2 record of exactly the head (`agent_hub.automerge.review_columns`, docs/platform/pull-request-records.md, the readers that end with the comments).
A session gives the class only when the pull request's text declares one and the review confirms it.

## Added

- Contract: `ops/objects.json`
  - Added: the optional `automerge_class` of `$defs/review_record`, the parameter `record` of `review.verdict`: `bugfix`, `feature_off` or `tests` (ADR-1276), the class of the review's line `Auto-merge class confirmed: <class>`; absent when the review confirms none.
- Contract: `api/device-operations.request.json`
  - Added: the optional `automerge_class` of `review_record`: one of the same three classes, absent or null for none, sent only towards a hub with `limits.api` 14 or more.
  - A class outside the closed list is a malformed registration (`400 request_invalid`).
- Contract: `api/objects.json`
  - Added: the optional `automerge_class` of `review` in `$defs/pull_record`: the class the review confirms, null for none; absent from a hub before `limits.api` 14.
- Contract: `api/device-state.response.json`
  - Changed: the description of `limits.api`, now 14.

No field of an existing answer changes while the switch is off.

## Hub

- `limits.api` rises to 14 (`agent_hub.operations.device_state.API`): the hub takes `automerge_class` in `review_record`.
- Check H3f (`agent_hub.operations.review_records.RecordFacts`) takes the class and stores it with the record (`agent_hub.records.store.insert_record`); the store's check refuses a class outside `agent_hub.records.lists.AUTOMERGE_CLASSES` and a class on another kind (`review_facts`).
- The record's answer (`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/records` and `head_records` of the pull request's answer) names it in `review.automerge_class`, null for none; the statements stay the same reads by key and index range (ADR-1191).
- While `records_decide` is on, the statements that already read the review columns of a decision (`agent_hub.automerge.review_columns.COLUMNS`) also read the class of each run's counted record, on the same indexes, and a declared class merges only when both name it; with the switch off nothing reads it there.
  The same statements also read the time of the Review 1 record of exactly the head, which ends a person's draft hold of auto-merge that is older; no field of a contract changes for it.
- Migration `20261224090002_pull_record_automerge_class` adds the column `automerge_class` to `hub.pull_record`, NULL for none and on every other kind.

## Runner

- The runner's check of `record` (`agent_runner.operations.checks`) takes the optional class of the closed list.
- The runner names the class in `review_record` only towards a hub with `limits.api` 14 or more (`agent_runner.operations.review_record.hub_takes_class`, the line `review_class` of `agent_runner.operations.record_fields.KINDS`); towards an older hub the facts go without it, and a record without a class names none.
- The runner version rises by one raise file, `runner_raises/PR-2425.json` of both packages, kind `rule` (ADR-1299, amendment of 2026-12-22): an older runner refuses the field `automerge_class` in `record` and names no class in `review_record`; `MINIMUM` stays as it is (ADR-1932).

## Fixtures

- `api/device-operations.request/valid/review-record-automerge-class.json`, `valid/review-record-automerge-class-none.json`, `invalid/review-record-automerge-class-unknown.json`.
- `ops/review.verdict.params/valid/with-record-automerge-class.json`, `invalid/record-automerge-class-unknown.json`, `invalid/record-automerge-class-null.json`.
- `api/pull-records.response/valid/review-automerge-class.json`, `invalid/review-automerge-class-unknown.json`.
