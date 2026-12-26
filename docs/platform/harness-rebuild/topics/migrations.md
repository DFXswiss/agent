<!-- when: you add a database migration, or the platform names a migration of your branch -->
<!-- for: op:github.push -->
# Migrations in parallel branches

This holds in a repository whose base branch has `.agent/migrations.json`; the file names the series.
Many branches add migrations at once, and the first one merged keeps its place.

- Never edit, rename or remove a migration that is on the base branch: databases have applied it and check its bytes.
  A change is a new migration.
  When your branch already changed one, restore its exact name and bytes.
- Refer to a migration by its full stem (`0050_operation_quota`), never by its number alone.
- Create, rename and repair with the repository's tool where its `CONTRIBUTING.md` names one.
- A series that `.agent/migration-ids.json` names takes an ID: `<UTC time in 14 digits>_<name>.sql`.
  Name a migration it builds on in a header line `-- requires: <stem>`.
- Every other series is numbered without gaps: your files take the next free numbers in the order they must run.

## When the platform names a finding

The status `agent/migrations`, the page of the pull request or a notice names the finding and the place to take.

- Rename only the migrations of your own branch, with all later ones of that series in their order.
- Update the references to them only in files your branch adds or changes.
  A reference to a migration or a decision record that is on the base branch stays as it is.
- When a notice says that the platform renamed it already, check the branch out again.

## A duplicate that is already on the base branch

Only then may a migration on the base be renamed, and only one that no release shipped (`released.txt` of the series
lists the shipped ones).

- Move the unreleased migrations of the series from the duplicate on.
  Keep their bytes and dependencies, and update every reference.
- Name in the pull request the duplicate, the release commits you compared with, and the dependencies.
<!-- for end -->
