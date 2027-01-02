# PULL-RECORDS-OUTSIDE-HUB – the hub reads and marks Ready outside the core repositories

The concept is [pull request records](../../docs/platform/pull-request-records.md), section "The hub acts outside the core repositories".

Additive contract change (ADR-027 section 3) behind the feature switch `pull_records_outside_hub` (`src/agent_hub/features.json`, off in every environment), which acts only together with `pull_records` and `pull_records_all_repositories`.
While any of the three is off the hub answers no new value, and every existing answer stays as it was.

## Added

- Contract: `api/config.response.json`
  - Added: the switch `pull_records_outside_hub` in `features`.
- Contract: `api/device-operations.response.json` (`ready_target.refused`)
  - Added: the reasons `guard_sets_ready`, `merge_blockers`, `no_checks` (#2549: a head without any check run or status, never green), `checks_not_green`, `conflict` and `mergeability_unknown`, only for a pull request outside the core repositories with a row of `hub.pull_record_pull`.
  - Added on 2026-12-25 (ADR-695, addendum of that day): `waits_for` (the label `waits-for:<login>`) and `earlier_open` (the line `Merge order` names an earlier pull request of the repository with an open row), as for a core repository.
  - Added on 2027-01-02 (ADR-695, addendum of that day): `ci_unread`, a head without any check while the hub could not read whether GitHub can show one; `no_checks` is then only a head a workflow runs for.
    An older runner words it generically, as any reason it does not know.
  - Such a pull request is decided from its row, its review records and the hub's own read of it instead of `not_coordinated`; an accepted one answers `{accepted: true}` as for a core repository, and the hub marks it ready itself.
  - A runner of ADR-1939 already takes any reason of the form `^[a-z][a-z0-9_]{0,63}$` and words one it does not know generically, so no runner release is needed; this change adds the runner's own sentences for the five reasons, and #2549 the one for `no_checks`.
- Contract: `api/objects.json` (`merge_request.origin`) and `audit/pr.merge_request.json` (`origin`) (#2558)
  - Added: the origin `records_outside`, a request the hub asked for a pull request outside the core repositories (`agent_hub.records.outside_merge`).
  - Only such a request carries it, and the hub makes one only while the switches `pull_records_outside_hub` and `merge_executor` are on.
  - The tool (`agent-platform merge list`) and the web's merge page name the origin in their own words (`web/src/core/merges/model.ts`, `merge.*.json`).

No body, code or field of an existing answer changes while the switch is off.

## Hub

- Migration `20261224101011_pull_record_pull_hub` adds to `hub.pull_record_pull` the hub's read (`state`, `facts`, `read_at`) and the accepted Ready with its outcome (`ready_head`, `ready_operation`, `ready_actor`, `ready_at`, `ready_outcome`), all NULL without a default, with two partial indexes and the history trigger recreated so a change of `read_at` alone keeps no version.
- The reader pass `pulls.read` reads at most five due rows per pass (`agent_hub.records.outside_read`), and the job `records.outside_write` marks an accepted Ready ready with the Ready-only writer the hub's start registers (`agent_hub.prflow.ready_writer`).
- Migration `20261224111500_pull_record_pull_light` (#2549) adds `light_head`, `light_at` and `light_outcome`, all NULL without a default, with the partial index `pull_record_pull_light_due`.
  A clean Review 1 record of the row's head marks the start of its light checks, and the job `records.outside_light` dispatches the light workflows of the trusted `.github/pr-guard.json` through `actions.dispatch`; no answer of the API changes for it.
  The same migration adds `read_due_at`, NULL without a default, the time the hub's last read named for the next one (the read budget, `agent_hub.records.outside_read`).
  It makes `pull_record_pull_due` anew on `read_due_at`, and adds `pull_record_pull_changed` (the rows changed after their last read) and `pull_record_pull_compare` (the Readies GitHub answered without their head, waiting for their comparison with a later read).
  It makes the history trigger anew, so a change of `read_due_at` alone keeps no version.
- Migration `20261224121328_pull_record_pull_merge` (#2558) adds `merge_head`, `merge_base`, `merge_facts`, `merge_failure`, `merge_built_at` and `merge_asked`, all NULL without a default, with two partial indexes, and admits the origin `records_outside` in `hub.merge_request`.
  The reader builds the facts of auto-merge of such a pull request with the builder of the core repositories, and the job `records.outside_merge` asks the one merge executor for its merge on the rule and the conditions of a core pull request (`assess.assess`), never into a release base.
- Migration `20261224133446_pull_record_pull_recheck` (the review findings of #2549) makes `pull_record_pull_due` anew on every row that is not merged, so a closed row and one `out_of_scope` are read again every half hour for a week.
  It adds `pull_record_pull_ready_claimed` and `pull_record_pull_light_claimed`, from which the jobs settle a claim a stopped hub left behind; no column is added and nothing is deleted.
  A refusal of Ready that a newer read may change now makes the row due for the reader's next pass; the answer of the API does not change for it.
- Migration `20261224160514_pull_record_pull_merge_built` (the review findings of #2558) makes `pull_record_pull_merge_due` anew on `merge_built_at`, so the reader builds a row never built first, then the oldest build; no column is added and nothing is deleted.
  The hub's read keeps the base of the pull request, and the merge outside the core repositories asks nothing for, and its executor refuses, a pull request whose base changed after its build; no answer of the API changes for it.
- The provider's text of the Ready mutation now equals what `prflow.live` sends (`pullRequest { headRefOid isDraft }`), so the provider admits the hub's own Ready of the core repositories as well.

## Roll-out

Update the hub; the hub's own work needs no runner release, while the session rules of it need the guest image and the runner of OUTSIDE-HUB-RULES (last point).
The tool and the web that name the origin `records_outside` are released before the switch is turned on, so a person's list of merge requests never shows an origin it does not know (#2558).
The merge takes the role `writer` and its operation `merge` (`contents` and `pull_requests` write) of the shared provider, which the grant for `pull.lifecycle` already holds, so the admin grants nothing more for it.
The switch stays off until an admin granted the App's installation on the repositories outside the core list with `pull_requests` and `contents` write for `pull.lifecycle` and `actions` write for `actions.dispatch`, and the session rules state the Ready of such a pull request by the switch.
The session rules and the coordinator's hand-back state it by the switch since [OUTSIDE-HUB-RULES](OUTSIDE-HUB-RULES.md) (#2665): the guest image and the runner with that change are released before the switch is turned on, so every session reads the hub's own light checks, Ready and merge outside the core list once the hub acts there.
