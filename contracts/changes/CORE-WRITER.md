# CORE-WRITER – the hub names the account that writes a repository

An account that may only read a repository would write through its fork, where the hub starts no light checks (PR-LINK-FORK).
The hub now decides which account writes instead, and the device carries the answer out ([decisions/HOT-33.md](../../docs/platform/decisions/HOT-33.md), addendum of 2026-12-31).

Additive contract change (ADR-027 section 3), without a feature switch.
Hub migration `20270101060000_core_branch_place` adds the table the answer reads the state of a branch from, and `20270101150500_core_branch_place_unknown` lets it say that the state is not known.
Hub migration `20270102005500_core_branch_place_bounds` keeps the last push and the last deletion of a branch apart (#5535).
Hub migration `20270102015000_core_head_write_newest` adds the indexes of the newest write of a branch and of a task in it, and `20270102015100_installation_reach_writable` the repositories an installation is known to be allowed to write (#5535).

## Added

- Contract: `api/device-core-writer.request.json` and `api/device-core-writer.response.json`, route `GET /v1/device/core-writer/{owner}/{name}` (`api/INDEX.json`).
  - Query: `session`, `act` (`branch`, `pull` or `change`), `branch`, `number`, and the device's facts `fork=1`, `here=1`, `wrote`, `missing=1`, `chosen=1`, `named=1`, `login` and `opened`.
  - `wrote` is the ID of the event of the task's last write of the branch, whose time the hub compares with a deletion; without it `here=1` always counts.
  - `missing=1` (#5252) says that the device could not read what the task wrote on another device; the hub decides what that means and answers `history` where nothing may be written.
  - `named=1` says that the operation itself named the chosen identity; only that places a branch nothing else places, in the fork of that account.
  - Answer: `{writer: {identity, login, installed}, home}` or `{writer: null, reason, home}` with `session`, `fork`, `chosen`, `author`, `no_writer`, `unread`, `unknown` or `history`.
  - `home` (#5535) is where the branch lives: `repository`, `fork`, or null for `change` and for `session`, `unread`, `unknown` and `history`.
    The hub always sends it; an older runner ignores it, and a runner of the field refuses an answer without it.
- Contract: `ops/objects.json#/$defs/result_github_push` has the optional `fork_of`, the repository the fork of a push is of; a guest of before it gets the result without the field (`HOT-33-fork-of`).
- Contract: `audit/read.device.core_writer.json` and the audit action `read.device.core_writer` (`enums/audit-actions.json`).

## Hub

- `agent_hub.pulls.device_writer` answers from the database with one statement after the device's view; it writes nothing and asks GitHub nothing.
- It names the platform's own App in every repository its installation is known to reach, coordinated or not; `installed` is always true, and a runner takes no account without it.
- The hand-off of a delivered push keeps whether the branch is there or deleted (`hub.core_branch_place`), and a task's write counts only until a later deletion, by GitHub's time of it.
- It keeps the newest time GitHub named and the latest possible time of the last push and of the last deletion; the place is unknown while they prove no order, in whatever order the deliveries come.
- A delivery without GitHub's time counts from when the hub received it; a task's write from before the latest possible deletion proves nothing.
- It keeps it also when the rest of the hand-off fails and while the repository is not listed; after a push GitHub lists and the hub never stored the kept place counts as unknown.
- A write in the hub's record counts from the time its operation began, and not once such a lost push followed it; one the hub heard of only after a deletion leaves the place unknown.
- After `fork=1` with `wrote` the branch goes on in the repository where the hub's record names a later write of the task there.
- A push after the deletion, or after the lost push, says that the branch is there, not that it is the task's: only a write since then takes the branch out of the fork (#5535).
- An App whose installation may not write contents and pull requests of the repository is not named (`hub.installation_reach.read_only`, hub migration `20270102001700_installation_reach_read_only`).
- It is named only where GitHub's last answer itself said that it may (`writable`); an answer that did not say it, as one a hub of before kept, is `unread` until the next one (#5535).
- An answer that may lack repositories of a further installation is no word about one it does not name: `unread`, never `no_writer` (hub migration `20270102060000_installation_reach_partial`).
- It is so only for the accounts whose installation GitHub did not confirm, where the hub knows them (`partial_owners`), and there also for a repository the kept answer calls read only (#5708).
- So is an answer older than GitHub's delivery that the repository was made, renamed or moved, or that an installation of its account gained repositories or rights (#5708).
- Once GitHub says that the installation is removed or suspended, its App is named no more, until a later answer.
- A delivery that says that an installation changed makes the hub ask GitHub again at once, so accepted permissions count without the wait for the ask every 300 seconds (#5535).
- The place of a branch counts the characters of its name, as the operations do (hub migration `20270102001800_core_branch_place_characters`).

## Runner

- `agent_runner.github.branch_home` asks only when GitHub's answer for the repository says that the acting account may not push.
- After `fork`, `chosen`, `author` and `no_writer` the acting account goes on, in the place `home` names.
- With `home` `repository` the pull request comes from the repository itself, and no fork is looked for at GitHub.
- With `home` `fork` it comes from the fork; an account without one, or a fork without the head, is `not_found`, never the repository.
- An answer without `home`, of a hub of before the field, is refused (`upstream_error`) for every operation that writes a branch or opens a pull request.
- After `session`, `unread`, `unknown` and `history`, with an older hub (`404`) and with one that cannot answer now, the operation fails visibly (`upstream_error`) and says what is missing; it is never sent to a fork for it, and the device reads nothing at GitHub to close the gap.
- An account with `installed` false, which the hub of #4889 named without having verified its installation, is refused like `unread`.
- The raises `PR-4889.json`, `PR-4995.json`, `PR-5185.json`, `PR-5252.json` and `PR-5535.json` (`src/agent_runner/runner_raises/`, the same bytes in `src/agent_hub/runner_raises/`) name what an older runner does not carry out.

## Fixtures

- `api/device-core-writer.request/valid/branch.json`, `valid/change.json`, `valid/pull.json`, `valid/missing-history.json`, `invalid/missing-zero.json`, `invalid/missing-session.json`, `invalid/unknown-act.json`, `invalid/fork-zero.json`, `invalid/login-of-an-app.json`, `invalid/pull-without-branch.json`, `invalid/change-without-number.json`.
- `api/device-core-writer.response/valid/writer.json`, `valid/no-writer.json`, `valid/unknown.json`, `valid/unread.json`, `valid/history.json`, `valid/head-in-the-repository.json`, `invalid/missing-home.json`, `invalid/missing-installed.json`, `invalid/missing-reason.json`, `invalid/unknown-reason.json`, `invalid/person-login.json`.
- `ops/github.push.result/valid/fork-of.json`.
- `audit/read.device.core_writer/valid/basic.json`, `invalid/extra-field.json`, `invalid/wrong-type.json`.
- `api/device-core-writer.request/valid/largest-number.json`, `invalid/number-too-large.json`: a pull request number is at most 2147483647, as the route takes it.
