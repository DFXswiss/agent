# Why the hub does not merge a pull request outside the core repositories, and who can

Additive change ([pull request records](../../docs/platform/pull-request-records.md), "The hub acts outside the core repositories"): the hold the hub keeps on such a pull request is shown and audited.

- Contract: `api/objects.json`
  - Added: the optional field `hold` of `$defs/pull_record_pull`, `{reason, merged_by, at}` or null: the first open condition or why the merge executor took no request, who can merge the head (`person` where the hub never merges it by itself, whatever the reason names, or `hub` once nothing is open any more) and the time of the hub's build that says so.
  - An older hub leaves it out, and the page then shows no hold.
  - The reasons `ready_refused` and `light_refused` (#4756) name a write the hub was refused at the head, at the time it was asked for; the form is the same.
- Contract: `audit/pr.merge_held.json`, `enums/audit-actions.json`
  - Added: the audit action `pr.merge_held` `{number, reason, merged_by}` (group `pr`), actor the hub, target the row of the pull request (`pull_record_pull`), in the workgroup and the task of that row.
  - One row while the hub's builds of a head find the same reason again; a reason the merge executor gives is written at most once per build, of which the hub makes at most 30 an hour.
- Fixtures: `api/pull-records.response/valid/outside-held.json`, `invalid/hold-unknown-merger.json`; `audit/pr.merge_held/`.
