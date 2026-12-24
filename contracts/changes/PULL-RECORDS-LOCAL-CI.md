# PULL-RECORDS-LOCAL-CI – the local CI record of a pull request, beside the report comment or alone

The concept is [pull request records](../../docs/platform/pull-request-records.md), section "The local CI record".

Additive contract change (ADR-027 section 3) behind the feature switches `pull_records`, `pull_records_local_ci` (the switch of the kind) and `records_decide` (`src/agent_hub/features.json`).
While `pull_records` or `pull_records_local_ci` is off the hub ignores the new field, stores no record, and every existing answer stays as it was.
With `pull_records` and `pull_records_local_ci` on the record is stored beside the report comment; with `records_decide` on as well the record alone counts and the comment is not posted (owner decision of 2026-12-23: one hard switch, no comparison of comment and record).

## Added

- Contract: `api/device-operations.request.json`
  - Added: `local_ci_record` of the registration of a `github.comment` that carries a local CI report of schema `dfx-local-ci/v2`: `{repo, number, head_sha, base_sha, ran_at, private, omitted?, jobs:[{id, result, exit_code, duration_ms, timeout_ms, digest}]}`, at most 32 jobs.
  - `digest` is the SHA-256 in lower-case hex of the job's definition the run executed, the compact JSON array of its id, name, command and exact time limit in seconds (`agent_cli.local_ci_gate.job_digest`); it is the only trace of the job's name and command.
  - Added: `{repo, number, unreadable: true}` for a report the runner cannot carry (another schema or repository, a machine block the parser refuses, facts out of the bounds).
  - It is sent only towards a hub with `limits.api` 13 or more whose device state names `limits.local_ci_record` true; it names no command, no job name and no file.
- Contract: `api/device-operations.response.json`
  - Added: `local_ci_record` of an accepted registration: `{accepted: true}` when the hub stored the record, `{accepted: true, post: false}` when it stored it while the record alone counts (the device posts no comment), `{refused: <reason>}` when it stored none.
  - The reasons: `not_core`, `ci_facts`, `not_kept`, `stale_head`, `not_linked`, `local_ci_recorded`; while `records_decide` is off none of them refuses the comment.
  - Added: `local_ci_record: {refused}` of a rejected registration, while the record alone counts, for every reason but `not_core`.
- Contract: `audit/operation.accepted.json`
  - Added: the optional detail `local_ci_record`, what check H3g decided: `accepted`, `recorded` (stored while the record alone counts) or one of the reasons above.
- Contract: `audit/operation.rejected.json`
  - Added: the optional detail `local_ci_record`, the reason check H3g refused the registration while `records_decide` is on.
- Contract: `ops/objects.json`
  - Added: the optional field `local_ci_record` of the result of `github.comment` (`$defs/result_github_comment`): `{accepted: true}`, `{accepted: true, posted: false}` without `comment_id` and `url` when the record alone counts and nothing was posted, or `{refused, message}` when the comment was posted without a stored record.
- Contract: `api/objects.json`
  - Added: the optional field `local_ci` of `$defs/pull_record`: `{base_sha, ran_at, runner_version, private, omitted, passed, counts, jobs}` for a record of kind `local_ci`, null for every other kind.
- Contract: `api/device-core-local-ci.request.json` and `api/device-core-local-ci.response.json`, route `GET /v1/device/core-local-ci/{owner}/{name}/{number}?head=<sha>` (`api/INDEX.json`).
  - `{records: false, reason}` (`switch`, `not_core`) where the comments decide, or `{records: true, head_sha, pull, local_ci: [{ran_at, base_sha, private, omitted, jobs}]}`, at most 20 records, newest run first, each job with its `digest`.
- Contract: `audit/read.device.core_local_ci.json` and the audit action `read.device.core_local_ci` (`enums/audit-actions.json`).
- Contract: `api/config.response.json`
  - Added: the feature `pull_records_local_ci`, the switch of the kind `local_ci`.
- Contract: `api/device-state.response.json`
  - Added: the optional booleans `limits.local_ci_record` (the hub stores local CI records: `pull_records` and `pull_records_local_ci` on) and `limits.local_ci_decides` (the record alone counts: `records_decide` on as well), read from the hub's switches without a statement (`agent_hub.records.kinds`).
  - Absent (an older hub) both are off for the runner.

## Hub

- `limits.api` of `GET /v1/device/state` is 13.
- Check H3g of the registration (`agent_hub.operations.local_ci_records`) checks the facts and stores the record in the accepting transaction (`agent_hub.records.store.insert_record`).
- The record is kept as new nullable columns of `hub.pull_record` (migration `20261223200500_pull_record_local_ci`), unique per repository, number, head, session and `ran_at`.
- The digests of the jobs are kept in `ci_digests` (64 lower-case hex digits each, one per job); the page of the records (`api/objects.json`) does not show them.
- `runner_version` is the hub's own `hub.device.runner_version` of the registering device.
- The route `GET /v1/device/core-local-ci/{owner}/{name}/{number}` (`agent_hub.records.device_local_ci`) reads the repository, the pull request and at most 20 records of the head, each by an index; it writes nothing.

## Runner

- The runner follows the flags of the device state and decides nothing about the switches (`agent_runner.operations.record_kinds`).
- A stored record that alone counts is not posted (`agent_runner.github.comments`).
- The approval gate reads the records of the head from the hub only while `limits.local_ci_decides` is true (`agent_runner.github.a38_local_ci`) and the guard judges them instead of the author's report comment.
- Each record is written as the report comment its run would have posted, with the trusted policy's name and command of a job only where the digests are equal (`agent_cli.local_ci_gate`), and judged by the guard's own selection and report gate.
- The raise `PR-2347.json` (`src/agent_runner/runner_raises/`, the same bytes in `src/agent_hub/runner_raises/`) names what an older runner does not carry out.

## Fixtures

- `api/device-operations.request/valid/local-ci-record.json`, `valid/local-ci-record-omitted.json`, `valid/local-ci-record-unreadable.json`.
- `api/device-operations.request/invalid/local-ci-record-command.json`, `invalid/local-ci-record-digest-upper-case.json`, `invalid/local-ci-record-33-jobs.json`, `invalid/local-ci-record-without-base.json`, `invalid/local-ci-record-unreadable-false.json`, `invalid/local-ci-record-unreadable-with-head.json`.
- `api/device-operations.response/valid/local-ci-record-accepted.json`, `valid/local-ci-record-not-linked.json`, `valid/local-ci-record-alone.json`, `valid/local-ci-record-alone-refused.json`, `invalid/local-ci-record-refused-unknown.json`, `invalid/local-ci-record-post-true.json`, `invalid/local-ci-record-rejected-not-core.json`.
- `audit/operation.accepted/valid/local-ci-record.json`, `valid/local-ci-record-alone.json`, `invalid/local-ci-record-unknown.json`.
- `audit/operation.rejected/valid/local-ci-record.json`, `invalid/local-ci-record-not-core.json`.
- `audit/read.device.core_local_ci/valid/basic.json`, `invalid/extra-field.json`, `invalid/wrong-type.json`.
- `ops/github.comment.result/valid/local-ci-record-stored.json`, `valid/local-ci-record-not-kept.json`, `valid/local-ci-record-alone.json`, `invalid/local-ci-record-refused-without-message.json`, `invalid/local-ci-record-alone-with-comment.json`, `invalid/local-ci-record-alone-without-comment.json`.
- `api/device-core-local-ci.request/valid/head.json`, `invalid/missing-head.json`, `invalid/short-head.json`, `invalid/extra-field.json`.
- `api/device-core-local-ci.response/valid/switch.json`, `valid/not-core.json`, `valid/no-pull.json`, `valid/recorded.json`, `invalid/missing-reason.json`, `invalid/reason-with-pull.json`, `invalid/command.json`, `invalid/without-digest.json`, `invalid/short-sha.json`.
- `api/pull-records.response/valid/local-ci.json`, `invalid/local-ci-job-name.json`.
