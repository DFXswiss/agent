# PULL-RECORDS-CLOSING-NOTICE – the closing comment and the notices of a pull request as records

The concept is [pull request records](../../docs/platform/pull-request-records.md), section "Closing and notice records".

Additive contract change (ADR-027 section 3) behind the feature switches `pull_records`, `pull_records_closing`, `pull_records_notice` and `records_decide` (`src/agent_hub/features.json`).
While `pull_records` or the switch of a kind is off the hub stores no record of that kind, ignores the new field of the notice, and every existing answer and text stays as it was.

## Added

- Contract: `ops/objects.json`
  - Added: the optional parameter `notice` of `github.update_issue` and `github.update_pull_request` (`$defs/pull_notice`): `{text}`, 1 to 4000 characters.
  - The device accepts it only for what the executor carries out: `github.update_issue` with `state` closed and no other change (on a pull request this type changes only the state), `github.update_pull_request` with a label `waits-for:<login>`; otherwise `params_invalid` with the pointer `/notice`.
  - The hub refuses facts that name anything else with `notice_facts`: a close only from `github.update_issue`, a login only from `github.update_pull_request`.
  - The parameters stay sealed for the hub; the device names the clear facts in the registration.
  - Added: the optional field `notice_record` of the results of both types (`$defs/notice_record_refused`): `{refused, message}` when the update is done but the hub kept no notice record.
- Contract: `api/device-operations.request.json`
  - Added: `notice_record` of a registration of either type that names `notice` and passed the local checks: `{repo, number, closes, waits_for}`, sent only towards a hub with `limits.api` 13 or more.
- Contract: `api/device-operations.response.json`
  - Added: `notice_record` of an accepted registration: `{accepted: true}` when the hub stored the record, `{refused: not_core|not_kept}` when it stored none and the update goes on.
  - Added: `notice_record` `{refused: notice_facts|not_worker}` of a rejection by check H3h, with the code `params_invalid`.
- Contract: `audit/operation.accepted.json`, `audit/operation.rejected.json`
  - Added: the optional detail `notice_record`, what check H3h decided.
- Contract: `api/objects.json`
  - Added: the optional fields `codes` and `login` of `$defs/pull_record`: the codes of a `closing` or `notice` record from a closed list of ten, and the GitHub login of a person-wait.

## Hub

- `limits.api` of `GET /v1/device/state` is 13.
- `GET /v1/config` names `features.pull_records_closing` and `features.pull_records_notice` (`api/config.response.json`).
- Migration `20261223201000_pull_record_codes` adds `codes` and `login` to `hub.pull_record`, their checks and the partial unique index `pull_record_closing_once`.
- The coordinator writes the `closing` record in the step that closes the head, with a closing job or, since #4711, without one; the guard of open pull requests writes a `notice` record with each order and person-wait count.
- Check H3h (`agent_hub.operations.notice_records`) stores a session's `notice` record in the accepting transaction.
- With `records_decide` on as well, nobody posts the closing comment, and the guard's notice asks for the `notice` parameter instead of comments.
- No route is added; the record reads name the two new columns.

## Fixtures

- `api/device-operations.request/valid/notice-record.json`, `invalid/notice-record-text.json`.
- `api/device-operations.response/valid/notice-record-not-core.json`, `invalid/notice-record-accepted-not-worker.json`.
- `ops/github.update_issue.params/valid/notice.json`, `ops/github.update_pull_request.params/invalid/notice-empty-text.json`.
- `ops/github.update_issue.result/valid/notice-record-not-kept.json`, `ops/github.update_pull_request.result/invalid/notice-record-without-message.json`.
- `audit/operation.accepted/valid/notice-record.json`, `invalid/notice-record-refusing-reason.json`.
- `api/pull-records.response/valid/notices.json`, `invalid/unknown-code.json`.
