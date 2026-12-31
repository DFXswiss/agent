# CORE-WRITER – the hub names the account that writes a core repository

An account that may only read a repository would write through its fork, where the hub starts no light checks (PR-LINK-FORK).
The hub now decides which account writes instead, and the device carries the answer out ([decisions/HOT-33.md](../../docs/platform/decisions/HOT-33.md), addendum of 2026-12-31).

Additive contract change (ADR-027 section 3), without a feature switch and without a migration.

## Added

- Contract: `api/device-core-writer.request.json` and `api/device-core-writer.response.json`, route `GET /v1/device/core-writer/{owner}/{name}` (`api/INDEX.json`).
  - Query: `session`, `act` (`branch`, `pull` or `change`), `branch`, `number`, and the device's facts `fork=1`, `here=1`, `chosen=1`, `login` and `opened`.
  - Answer: `{writer: {identity, login}}` or `{writer: null, reason}` with `session`, `not_core`, `fork`, `chosen`, `author`, `no_writer` or `unknown`.
- Contract: `audit/read.device.core_writer.json` and the audit action `read.device.core_writer` (`enums/audit-actions.json`).

## Hub

- `agent_hub.pulls.device_writer` answers from the database with one statement after the device's view; it writes nothing and asks GitHub nothing.

## Runner

- `agent_runner.github.branch_home` asks only when GitHub's answer for the repository says that the acting account may not push.
- An older hub answers `404`: the runner then takes the way through the fork as before and says what will not run there.
- After `unknown` it looks for the head of the new pull request in the repository, and asks again with `here=1` when it is there; else the acting account's way through its fork goes on as before.
- A hub that cannot answer now fails the operation visibly (`upstream_error`); it is never sent to a fork for it.
- The raise `PR-4889.json` (`src/agent_runner/runner_raises/`, the same bytes in `src/agent_hub/runner_raises/`) names what an older runner does not carry out.

## Fixtures

- `api/device-core-writer.request/valid/branch.json`, `valid/change.json`, `valid/pull.json`, `invalid/missing-session.json`, `invalid/unknown-act.json`, `invalid/fork-zero.json`, `invalid/login-of-an-app.json`.
- `api/device-core-writer.response/valid/writer.json`, `valid/no-writer.json`, `valid/unknown.json`, `invalid/missing-reason.json`, `invalid/unknown-reason.json`, `invalid/person-login.json`.
- `audit/read.device.core_writer/valid/basic.json`, `invalid/extra-field.json`, `invalid/wrong-type.json`.
