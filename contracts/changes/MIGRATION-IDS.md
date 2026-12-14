# MIGRATION-IDS – contract changes (migration IDs instead of numbers)

ADR-027 section 3 (not additive: a strict older client refuses a 14-digit version and the new finding kind).
Decision: ADR-504 section 9 (contract) and section 6 (findings).

## Device requests (`requests/objects.json`)
- `migration_check.findings[].code` adds `requires`: a `-- requires:` line of a new migration in a series that takes IDs
  names a migration that is missing in that series or not older (`free` is null).
- `migration_check.findings[].free` holds, in a series named in `.agent/migration-ids.json` of the base, a suggested ID
  (14 digits) for `name` and `duplicate`, or null while no ID exists yet (only the time of creation makes a first ID)
  or when none would fit 14 digits; in a numbered series the number to take, as before.
- `migration_check.added[].version` and `migration_check.overlaps[].version` lose the maximum 9999; the maximum is the
  largest ID of 14 digits, 99999999999999.
- `migration_check.added[]` adds the optional `late`: for a new ID below the highest ID of its series on the base, that
  highest ID (the migration applies after it on existing databases).
  Absent for every other migration.

Fixtures (`fixtures/requests/github.pull_status.response/`): `valid/migration-ids.json` (suggested IDs, `requires`, a
late migration, an ID overlap), `invalid/migrations-late-not-an-id.json` (`late` below the first ID) and
`invalid/migrations-version-too-large.json` (a version of 15 digits).

## Rollout
Hub and web client first, the agent tool (`agent_platform.pullstate`) with them, runners last.
Until a runner runs the
new code it sends no ID, no `requires` and no `late` (it has none to send), so the new clients accept its answers.
