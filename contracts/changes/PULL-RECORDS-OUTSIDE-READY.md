# PULL-RECORDS-OUTSIDE-READY – Ready of a pull request outside the core repositories, from the records

The concept is [pull request records](../../docs/platform/pull-request-records.md), step "All other repositories" of "Order of the work", section "Ready from the records outside the core repositories".

Additive contract change (ADR-027 section 3) behind the feature switch `pull_records_all_repositories` (`src/agent_hub/features.json`, off), which acts only together with `pull_records`.
While the switch is off the hub answers no new field, a device names no new field, and a Ready outside the core repositories stays `not_coordinated` exactly as before.
It builds on PULL-RECORDS-ALL-REPOSITORIES (the rows of `hub.pull_record_pull` and their review records).

## Added

- Contract: `api/device-core-repos.response.json`
  - Added: `ready_outside` (`true`), present exactly with `all_repositories`: the hub decides Ready outside the list from its records and takes the facts of the device.
  - Fixtures: `valid/ready-outside.json`, `invalid/ready-outside-false.json`.
- Contract: `api/device-operations.request.json`
  - Added: `ready_target.outside` (`open`, `checks`, `mergeable`, `draft_events`, `auto_ready`), only with `wanted` true: the facts of the pull request the device read at GitHub in the pre-check of `github.update_pull_request`.
  - The device names it only toward a hub that answers `ready_outside` and only for a repository outside the hub's list; a hub without this change would refuse the unknown field.
  - Fixtures: `valid/ready-target-outside.json`, `invalid/ready-target-outside-checks.json`.
- Contract: `api/device-operations.response.json`
  - Added: `ready_target.writer` (`device`) with `ready_target.head_sha`, both or neither, in an accepted answer: the session's device writes the Ready itself, only at exactly that head.
  - Added: the reasons `guard_sets_ready`, `merge_blockers`, `checks_not_green`, `conflict` and `mergeability_unknown` of `ready_target.refused`.
  - Fixtures: `valid/ready-target-accepted-device.json`, `valid/ready-target-refused-outside.json`, `invalid/ready-target-accepted-device-without-head.json`.
- Contract: `audit/operation.accepted.json`
  - Added: the optional detail `ready_writer` (`device`) of an accepted Ready the session's device writes, from which a repetition of the registration answers the same.
  - Fixtures: `valid/ready-writer-device.json`, `invalid/ready-writer-hub.json`.

No body, code or field of an existing answer changes while the switch is off.

## Hub

- Check H3e (`agent_hub.operations.readying.outside_decision`, `agent_hub.records.outside_ready`) decides a pull request of a repository the organization does not list at all from its row, the merge blockers of its Review 1 and Review 2 record of the row's head and the device's facts.
- A person's draft hold is read with the hub's own rule (`automerge.rules.draft_hold`), from the draft events the device named.
- A repository whose trusted `.github/pr-guard.json` sets `lifecycle.auto_ready` is refused with `guard_sets_ready`: the A38 guard keeps Ready there.
- An accepted Ready records no intent and answers the writer `device`; the decision's audit row keeps it (`ready_writer`), so a repetition answers the same with the audit row it reads anyway (`REPLAY_AUDIT`) and no statement of its own.
- No migration: the statements use `pull_record_pull_key`, `pull_record_outside_review` and `core_repo_listed_name`.
- Merging is unchanged.

## Runner

- The pre-check (`text_gate.ready_checked`, `github.ready_outside`) reads the facts with the operation's own client and the readers the device has: the pull request, `merge.checks_of`, the timeline and `automerge.trusted_config`.
- Whether the hub wants the facts comes from the device's one reader of `GET /v1/device/core-repos` (`contexts.involvement`), whose last answer the daemon keeps: a pre-check asks the hub only when no answer is kept yet.
- The executor writes `markPullRequestReadyForReview` only with the hub's answer `writer` `device`, only while it reads exactly the accepted head, and only under the sealed permit `ready_shapes.device_ready`.
- An answer of GitHub that names another head puts the pull request back to draft at once and fails `rights_denied` with `ready_rule=stale_head`; when GitHub refuses that way back, the device logs `ready_revert_failed` and the refusal names it (`pull_update.REVERT_FAILED`).

## Roll-out

Update the hub first, then the runners.

- An older hub answers no `ready_outside`, so a runner names no facts and the hub answers `not_coordinated` as before.
- A runner below the raise `runner_raises/PR-2415.json` names no facts and writes no Ready: such a pull request stays a draft until a person marks it ready.
- The hub's `MINIMUM` stays as it is.
