# PULL-RECORDS-OUTSIDE-HUB – the hub reads and marks Ready outside the core repositories

The concept is [pull request records](../../docs/platform/pull-request-records.md), section "The hub acts outside the core repositories".

Additive contract change (ADR-027 section 3) behind the feature switch `pull_records_outside_hub` (`src/agent_hub/features.json`, off in every environment), which acts only together with `pull_records` and `pull_records_all_repositories`.
While any of the three is off the hub answers no new value, and every existing answer stays as it was.

## Added

- Contract: `api/config.response.json`
  - Added: the switch `pull_records_outside_hub` in `features`.
- Contract: `api/device-operations.response.json` (`ready_target.refused`)
  - Added: the reasons `guard_sets_ready`, `merge_blockers`, `no_checks` (#2549: a head without any check run or status, never green), `checks_not_green`, `conflict` and `mergeability_unknown`, only for a pull request outside the core repositories with a row of `hub.pull_record_pull`.
  - Such a pull request is decided from its row, its review records and the hub's own read of it instead of `not_coordinated`; an accepted one answers `{accepted: true}` as for a core repository, and the hub marks it ready itself.
  - A runner of ADR-1939 already takes any reason of the form `^[a-z][a-z0-9_]{0,63}$` and words one it does not know generically, so no runner release is needed; this change adds the runner's own sentences for the five reasons, and #2549 the one for `no_checks`.

No body, code or field of an existing answer changes while the switch is off.

## Hub

- Migration `20261224101011_pull_record_pull_hub` adds to `hub.pull_record_pull` the hub's read (`state`, `facts`, `read_at`) and the accepted Ready with its outcome (`ready_head`, `ready_operation`, `ready_actor`, `ready_at`, `ready_outcome`), all NULL without a default, with two partial indexes and the history trigger recreated so a change of `read_at` alone keeps no version.
- The reader pass `pulls.read` reads at most five due rows per pass (`agent_hub.records.outside_read`), and the job `records.outside_write` marks an accepted Ready ready with the Ready-only writer the hub's start registers (`agent_hub.prflow.ready_writer`).
- Migration `20261224111500_pull_record_pull_light` (#2549) adds `light_head`, `light_at` and `light_outcome`, all NULL without a default, with one partial index.
  A clean Review 1 record of the row's head marks the start of its light checks, and the job `records.outside_light` dispatches the light workflows of the trusted `.github/pr-guard.json` through `actions.dispatch`; no answer of the API changes for it.
- The provider's text of the Ready mutation now equals what `prflow.live` sends (`pullRequest { headRefOid isDraft }`), so the provider admits the hub's own Ready of the core repositories as well.

## Roll-out

Update the hub; no runner release is needed.
The switch stays off until an admin granted the App's installation on the repositories outside the core list with `pull_requests` and `contents` write for `pull.lifecycle` and `actions` write for `actions.dispatch`, and the session rules state the Ready of such a pull request by the switch.
