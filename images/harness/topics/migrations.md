<!-- when: you add or change a database migration, resolve a merge, or the platform names a migration of your branch -->
<!-- for: op:github.push -->
# Migrations in parallel branches

This holds in a repository whose base branch has `.agent/migrations.json`, which names the series.
Many branches add migrations at once, and the pull request merged first keeps its number or ID.

- Never edit, rename or remove a migration that is on the base branch: databases have applied it and check its bytes.
  A change is a new migration.
  When your branch already changed one, restore its exact name and bytes and put the change into a new migration.
- Refer to a migration by its full stem (`0050_operation_quota`), never by its number alone, so a rename stays
  mechanical.
- Create, rename and repair migrations with the repository's tool where it has one; its `CONTRIBUTING.md` names it.
- A numbered series (`NNNN_<name>.sql`) has no gaps: the new migrations of your branch take the next free numbers after
  the highest one of that series on the base branch, in the order they must run.
- A series that `.agent/migration-ids.json` of the base branch names takes IDs instead: `<UTC time in 14
  digits>_<name>.sql`, the time of its creation.
  Name a migration it builds on in a header line `-- requires: <stem>`.

## When the platform names a finding

The status `agent/migrations` of the pull request, the page "Pull requests" or a notice names the finding.

- In a numbered series renumber all new migrations of your branch, in the order they must run.
  That order wins over the number the platform names.
- In a series with IDs give a migration a new ID only when the platform names a duplicate ID or a requirement,
  together with the later migrations of your branch in that series, in their order.
  A numbered migration of your branch that is not on the base branch takes an ID as well.
- Update the references to a renamed migration only in files your branch adds or changes.
- When a notice says that the platform renamed a migration already, leave it and follow the rest of the notice, for
  example check the branch out again.

While you rename or resolve a merge, a reference to a migration or a decision record that is on the base branch stays as
it is, unless your instruction asks for the change or the repair of a duplicate moves that migration.

## A duplicate that is already on the base branch

Only when the base branch itself holds two migrations with the same number or ID in one series, and the platform, a
runner or hub that does not start or the uniqueness test names it, may a migration on the base branch be renamed.

- Never rename one that a release shipped; `released.txt` of the series lists those.
- Move only the unreleased migrations of the series, from the duplicate on.
  A numbered one keeps its bytes, the numbers stay without gaps, and the order keeps every dependency.
- Rewrite every reference to a moved migration, also on lines that are on the base branch.
- Name in the pull request the duplicate, the release commits you compared with, that no release shipped the moved
  files, and the dependencies between them.
<!-- for end -->
