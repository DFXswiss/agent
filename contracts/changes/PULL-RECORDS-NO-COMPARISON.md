# PULL-RECORDS-NO-COMPARISON – no comparison of a review record with the review comment

The concept is [pull request records](../../docs/platform/pull-request-records.md), section "The one activation".

ADR-027 section 3 (breaking for the removed field).
Decision of the owner, 2026-12-23: "ich will keine ergleichsphase, ich will hart umschalten".
Before the one activation the review comments decide as today; from it on only the records decide; nothing compares the two.

## Removed

- Contract: `api/objects.json` `$defs/pull_record_counts`
  - Removed: `agreement:{agreed, differed}`, the comparisons of a review record with the review comment of the same head and run that agreed and that differed.
  - `additionalProperties: false` stays, so `counts` with `agreement` no longer follows the contract.
- The field was served only while the switch `pull_records` is on, which is off in every environment; no client of a released hub has read it.

## Hub

- `agent_hub.records.store` loses `compare_with_comment`, `compare_with_record`, `count_agreement` and `agrees`; the registration of a review record (`agent_hub.operations.review_records.record`) and the reader (`agent_hub.pulls.store`) compare nothing.
- The columns `hub.core_pull.record_agreed` and `record_differed` (migration `20261223190000_pull_record_agreement`) are retired: no code writes or reads them, and they keep their values; no migration drops them, and no stored data is deleted.
- `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` reads the counts with one column list less (`agent_hub.records.store.PULL_OF`); its statements stay the same in number and index.

## Web

- `web/src` never read `agreement`, and the page never showed a comparison, so no file of it changes.
- The web test fixtures (`web/tests/core/records/fixtures.ts`, `web/tests/core/records/contract/pull-with-records.json`) drop `agreement`.

## Fixtures

- `api/pull.response/valid/with-records.json` without `agreement`.
- `api/pull.response/invalid/records-with-agreement.json` (the former valid form) pins the removal; `invalid/records-without-agreement.json` is gone, since that form is the valid one now.

## Compatibility

Hub and web together; nothing is lost, since no environment serves the field.
