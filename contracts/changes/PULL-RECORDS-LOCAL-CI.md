# PULL-RECORDS-LOCAL-CI – the local CI record of a pull request, stored in addition to the report comment

The concept is [pull request records](../../docs/platform/pull-request-records.md), section "The local CI record".

Additive contract change (ADR-027 section 3) behind the feature switch `pull_records` (`src/agent_hub/features.json`, off).
While the switch is off the hub ignores the new field, stores no record, and every existing answer stays as it was.

## Added

- Contract: `api/device-operations.request.json`
  - Added: `local_ci_record` of the registration of a `github.comment` that carries a local CI report of schema `dfx-local-ci/v2`: `{repo, number, head_sha, base_sha, ran_at, private, omitted?, jobs:[{id, result, exit_code, duration_ms, timeout_ms}]}`, at most 32 jobs.
  - It is sent only towards a hub with `limits.api` 13 or more; it names no command, no job name and no file.
- Contract: `api/device-operations.response.json`
  - Added: `local_ci_record` of an accepted registration: `{accepted: true}` when the hub stored the record, `{refused: <reason>}` when it stored none.
  - The reasons: `not_core`, `ci_facts`, `not_kept`, `stale_head`, `not_linked`, `local_ci_recorded`; none of them refuses the comment.
- Contract: `audit/operation.accepted.json`
  - Added: the optional detail `local_ci_record`, what check H3g decided: `accepted` or one of the reasons above.
- Contract: `ops/objects.json`
  - Added: the optional field `local_ci_record` of the result of `github.comment` (`$defs/result_github_comment`): `{accepted: true}`, or `{refused, message}` when the comment was posted without a stored record.
- Contract: `api/objects.json`
  - Added: the optional field `local_ci` of `$defs/pull_record`: `{base_sha, ran_at, runner_version, private, omitted, passed, counts, jobs}` for a record of kind `local_ci`, null for every other kind.

## Hub

- `limits.api` of `GET /v1/device/state` is 13.
- Check H3g of the registration (`agent_hub.operations.local_ci_records`) checks the facts and stores the record in the accepting transaction (`agent_hub.records.store.insert_record`).
- The record is kept as new nullable columns of `hub.pull_record` (migration `20261223200500_pull_record_local_ci`), unique per repository, number, head, session and `ran_at`.
- `runner_version` is the hub's own `hub.device.runner_version` of the registering device.
- No route and no statement is added; the record reads name the new columns.

## Fixtures

- `api/device-operations.request/valid/local-ci-record.json`, `valid/local-ci-record-omitted.json`, `invalid/local-ci-record-command.json`, `invalid/local-ci-record-33-jobs.json`, `invalid/local-ci-record-without-base.json`.
- `api/device-operations.response/valid/local-ci-record-accepted.json`, `valid/local-ci-record-not-linked.json`, `invalid/local-ci-record-refused-unknown.json`.
- `audit/operation.accepted/valid/local-ci-record.json`, `invalid/local-ci-record-unknown.json`.
- `ops/github.comment.result/valid/local-ci-record-stored.json`, `valid/local-ci-record-not-kept.json`, `invalid/local-ci-record-refused-without-message.json`.
- `api/pull-records.response/valid/local-ci.json`, `invalid/local-ci-job-name.json`.
