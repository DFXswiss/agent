# ADR-504: Migration IDs instead of sequence numbers - every migration gets a unique, sortable ID when it is created

Status: Accepted (2026-12-03: the owner merged the draft #504 and released the build; the review fixes of #516 came
with the first build pull request #526).
Once switched on for a series (section 7, step 2), it supersedes for that
series ADR-027 §5 (a later migration takes the next free number) and ADR-386 sections 3 and 4 and the numbering rule of
section 1; the required check of ADR-386 §1 (without making "up to date before merging" a precondition) and the
check of ADR-386 §2 stay, the check with changed findings (section 6 below).
Series that are not switched on keep
ADR-027 §5 and ADR-386, with one amendment that applies to every series from the merge of step (0) of section 9,
independent of release A and the switch: migrations on develop that no release shipped may be renamed to repair a
duplicate number (section 7); ADR-027 §5, ADR-386 §1 to §4 and the ADR-497 step 4b paragraph then get the note
"Amended by ADR-504 §7".
Section 8, the export before every release, is partly superseded by
[ADR-618](618-platform-release-in-minutes.md) §1 (2026-12-04): a release takes a physical restore point, and only
when it has a pending migration.
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): §6 - the keeper's merge commit that converts and restamps is computed, signed and pushed by the central executor, with the workspace export and import sealed between the guest and the central executor (§2, §4, P4); devices of an organization keep this decision until D-538-1 (§6).
Superseded in part by [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (work package P9a, #1965, decision D-4): §6 - the branch keeper is gone and no platform commit converts or restamps a migration on a task branch any more;
the session does it itself (`scripts/new_migration.py --convert`/`--restamp`) and learns of a collision only from the status `agent/migrations` and the refusal of `github.merge` (`github.migration_note.merge_refusal`), which now carries the keeper's note;
the keeper's notice to an idle or suspended session has no counterpart yet (open, status of P9a in ADR-1316); and the transfer kinds `keeper_export` and `keeper_import` are refused (`header_invalid`).

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19)
- Deviates from DESIGN.md: no
- Summary: Hub and runner migrations stop using the gapless numbers `NNNN_<name>.sql`.
  A new migration is named `<UTC timestamp>_<name>.sql` (`20261203101530_task_links.sql`) when it is created, so two branches practically never pick the same name, and a merged name never changes.
  Hub and runner record the set of applied IDs and apply every missing one in ID order; checksums stay, an applied migration never changes.
  `version` stays the key of `schema_version` (widened to `bigint`), so the existing numbered files remain unchanged as the baseline and still sort first.
  The risk that ADR-386 named against this model - an existing database applies a late migration after newer ones - is checked, not assumed away: a test replays release histories (every release boundary alone and all together) and compares their schema with a fresh database, and the release dry run does the same against a schema copy of production.
  A migration that needs another one says so in a `-- requires:` header

As built (steps 3, 0, 2 and 4 of section 9): `released.txt` is seeded from the release commits 43 to 49 with the
first line `# seed 49`, since releases 48 and 49 were cut before step (0) was merged - where sections 4 and 7 say
`# seed 47`, read 49.
The first release cut after step (0) is release 50.
The contract keeps a maximum for `version`, the largest 14-digit ID, where section 9 says it loses its maximum.
In an
ID series the finding's `free` is null while no ID exists yet or none fits 14 digits (section 9 says it holds a
suggested ID).
The check moves a file of a repair only from the duplicate on and lets a restamped ID file change only
its `-- requires:` lines (section 6); a rename of a file that `released.txt` lists, or of one before the duplicate,
stays a plain `changed` also while `released.txt` cannot be trusted, where section 7 gives every rename next to a
duplicate "the review decides which files are unreleased" until then.
The source check of column positions is
`tests/platform/migrations/test_positions.py`.

## Context

The numbering of ADR-027 §5 and ADR-386 requires the versions 1..n without a gap or a duplicate.
With many branches
in parallel and several people and sessions merging, every branch with a migration races every other one for the next
number.
ADR-386 tried to catch this before the merge (status `agent/migrations`) and to renumber the losing branch
(branch keeper).
In practice it did not hold:

- 2026-12-01: runner `0049` twice (#320, #370), fixed by #380 - the reason for ADR-386.
- 2026-12-02 morning: hub `0061` three times, fixed by #467.
- 2026-12-02 evening: hub `0064_device_vm_queue` (#462) next to `0064_org_device_enrollment`, which production had
  already applied with release 47, and `0066` twice (#415, #465). #495 renumbers them; while it was open `0067_web_push`
  landed on develop, so #495 itself had to move from 0067/0068 to 0068/0069.
- Every time the hub of develop would not start (`failed files`), release 48 was blocked and the hub tests that
  migrate a database failed on develop.
- 2026-12-02, about 22:52 UTC: runner `0058` three times within a minute (`0058_vm_cordon` #487,
  `0058_golden_guest_changes` #491, `0058_moved_target` #497); no runner of develop started (`migration_invalid`).
  #507 was opened at 23:00 UTC on develop `974a203`, which showed only two of them, and renamed `0058_vm_cordon`; it
  was out of date when opened.
  Its session was then held up by the platform: the branch keeper's notice for the
  `changed` finding (ADR-386 §2 and §3, `keeper_migrations`) said that the migration "is on develop already and must
  not change - undo the change and add a new migration instead", in line with the harness rule "never edit, rename or
  remove a migration that is on the base branch ... restore its exact name and bytes" (`images/harness/RULES.md`,
  ADR-386 §4).
  A new migration cannot remove a duplicate file, so the rules left no way to repair develop; the session
  asked the owner, who decided in the task's chat to rename despite the rule because none of the files was applied
  anywhere.
  On 2026-12-03, about 06:33 UTC, #510 added `0059_keeper_findings` and `0060_moved_target_turn_start` on
  top. #514 renamed four files - two of them from #510, which were no duplicates but moved with the series - and was
  merged.
  The rules protect databases that applied a file; they do not tell an applied file from one that no release
  shipped.
- 2026-12-03 morning, right after #514: #470, #385 and #454 merged within 44 seconds; develop had hub `0070` twice
  (`0070_task_consumption`, `0070_context_start_failures` #454) and `0071` twice (`0071_platform_key` #470,
  `0071_sample_vm_values` #385), fixed by #517.
- On 2026-12-02 at 22:15 UTC, 15 open pull requests carried numbered migrations: hub 0062 (#440), 0064 (#385, #431,
  #432), 0067 (#384, #392, #433, #454, #477), 0068 (#384, #455, #470); runner 0057 (#431, taken), 0058 (#384, #392,
  #433, #458, #463, #470, #487, #491).
  Whatever order they merge in, all but one per number must be renumbered, and
  every renumbering rewrites references in specs, contracts and tests (#495 touched five files for two renames).

Enforcement was missing as well: the status `agent/migrations` was neither posted on those heads nor required, and
"up to date before merging" is not set on develop (an open point of the owner, ADR-497).
But even fully enforced, the
numbering only turns each collision into a rename after the review.
The deeper cause is the model: a number that
means "the next one" is only known at merge time, but it is written into the file name, the references and the
reviewed head long before.

What the current model relies on (ADR-386 "What relies on the gapless series"), and what becomes of it:

- `hub.schema_version` / `runner.schema_version (version int PK, name, checksum, applied_at)` - kept, `version` widens
  to `bigint` (section 3).
- Checksums of applied files (`migration_checksum_mismatch`) - kept unchanged.
- Hub: applied rows must be the prefix 1..k of the files (`pending`) - becomes a set rule.
- Runner: an applied version the code does not know is refused (`migration_unknown`) - kept unchanged.
- Backup: the export header lists the checksums `ORDER BY version`; restore requires the same list on the target -
  kept (same set, same ID order, same list).
  Restore also requires each row's columns in the target table's column
  order (`restore.py` `_Copier`, `tables.py` `schema_tables`); that changes to the set of column names (section 4).
- Two separate series, deployed apart - kept.

## Options compared

- Model: **Our numbers (ADR-027/386)**
  - How parallel migrations are handled: Gapless `NNNN`; collision refused, the later branch renames
  - Consequence for us: The race above.
    Renames after review invalidate reviewed heads and rewrite references.
- Model: **Flyway, default** (`outOfOrder=false`)
  - How parallel migrations are handled: Versioned files, history table with checksums and `installed_rank`; a pending version lower than the highest applied one is refused at validation
  - Consequence for us: Same serialization as today, only with other names: the later branch must take a higher version before it can deploy.
- Model: **Flyway `outOfOrder=true`**
  - How parallel migrations are handled: Same, but a late lower version is applied after the higher ones; checksums validated
  - Consequence for us: No race.
    Existing databases may apply in another order than a fresh one; Flyway leaves the check to the team.
- Model: **Rails** (timestamp versions)
  - How parallel migrations are handled: `schema_migrations` holds the set of applied versions; `db:migrate` applies every missing version in version order, also one older than the newest applied
  - Consequence for us: No race, simple.
    No checksums; ordering risk as above.
    The conflict on `schema.rb` serves as a manual signal.
- Model: **golang-migrate** (timestamps or sequence)
  - How parallel migrations are handled: Stores only the current version and a dirty flag; a migration below the current version is never applied (silently skipped)
  - Consequence for us: Unusable with parallel branches unless serialized again - the failure mode is a missing table in production.
- Model: **Alembic** (revision graph)
  - How parallel migrations are handled: Each revision names its `down_revision`; two branches from the same parent are two heads.
    `upgrade head` refuses them; `alembic merge` writes a merge revision that orders them, or `upgrade heads` applies both branches without an order between them
  - Consequence for us: With merge revisions: order explicit, but the merge revision is again a step after the other merge, and two parallel merge revisions collide.
    With `upgrade heads`: no race, but the same unchecked ordering risk as Rails.
- Model: **Django** (dependencies)
  - How parallel migrations are handled: Each migration lists its dependencies; two leaf nodes in an app are a conflict, `makemigrations --merge` writes a merge migration; applied set in `django_migrations`
  - Consequence for us: As Alembic with merge revisions.
    `django-linear-migrations` even forces a git conflict (`max_migration.txt`) to serialize on purpose.

Two families: models that **serialize** (Flyway default, Alembic and Django with merge revisions, our numbers) need an
action after every other merge - exactly what produced the seven colliding numbers above.
Models that **do not
serialize** (Rails, Flyway `outOfOrder`, Alembic `upgrade heads`) never collide but accept that an existing database
may apply a late migration after newer ones.
ADR-386 rejected the second family for that reason.
It is a real risk,
but a checkable one for us: our long-lived databases migrate at fixed points (a hub release, a runner release), so
the histories that can occur in production are known (section 4).
What Alembic and Django add over Rails - declared
dependencies - this decision takes as an optional `-- requires:` header, without making every migration name its
parent.

## Decision

### 1. ID and file name

- A migration is `<id>_<name>.sql` with `id` = the UTC time of its creation `YYYYMMDDHHMMSS` (14 digits) and `name`
  as today (`[a-z0-9_]{1,64}`).
  Example: `20261203101530_task_links.sql`.
- The ID is the `version` of `schema_version`.
  The baseline numbers (section 7) are below 10000, every ID is above
  it, so the series stays one ordered sequence without renaming a single file.
- IDs are unique across all series of a repository, not only within one: the tool takes an ID greater than every ID of
  every series on the branch, several migrations created in one run get consecutive IDs, and the check before the merge
  refuses an ID that any series of the base or the pull request already has (`duplicate`, section 6), also for a file
  named by hand.
  A loader sees only its own series; the check is what enforces the rule across series.
  So a stem
  (`20261203101530_task_links`) names exactly one migration, also when hub and runner each get a migration of the same
  name.
  References still say which series ("hub migration `20261203101530_task_links`").
- Two branches can still pick the same second.
  That is rare when people create migrations, and likely when the keeper
  converts many branches at the switch (section 6).
  The loader refuses a duplicate ID in its series (hub
  `failed files`, runner `migration_invalid`), and the check before the merge refuses it (`duplicate`, section 6), also
  when the other file is in another open pull request.
  Tie-break: of the open pull requests that share an ID, the one
  with the lowest pull request number keeps it (a merged one always keeps it); in every other one, that migration and
  the branch's later migrations of the same series are restamped, in their order, to consecutive IDs greater than every
  ID of the base and of the other pull requests that share it - by the keeper in a branch it manages, otherwise by its
  session or author with `--restamp`.
  Two restamps at the same moment on different devices can meet again; each round
  the lowest number keeps its ID, so the set shrinks and ends.
  A restamp is a rename of an unmerged file.
- A merged migration is never renamed, so a reference to it never needs a rewrite - with one exception, the repair of
  section 6: two migrations with the same ID on develop, at least one of them unreleased; only unreleased files move.

### 2. The tool to create a migration

`scripts/new_migration.py <series> <name> --purpose "<one line>" [--requires <stem>...]` (series from
`.agent/migrations.json`):

- writes `<dir>/<id>_<name>.sql` with a header `-- <id>_<name>: <one line purpose>` and, if given, one line
  `-- requires: <stem>` per requirement;
- `--convert <file>...` renames numbered migrations of the branch that are not on the base to IDs, in their order,
  with consecutive IDs (bytes unchanged, so the checksum stays), for the transition (section 7);
- `--restamp <file>` gives a new ID to a migration of the branch that is not on the base, and to the branch's later
  migrations of the same series in their order (duplicate ID, or a requirement on a migration with a larger ID,
  section 3);
- refuses to touch a file that is on the base branch, except `--restamp --repair` for the repair of section 6.

IDs apply only to the series a repository switches on (section 6, `.agent/migration-ids.json`); every other declared
series, in this or another repository, keeps the numbers and ADR-386.
A repository that switches a series on without
such a script names its files by the same rule, and its loader must accept IDs first; the check does not depend on
the script.

### 3. Applying: the set of applied IDs, missing ones in ID order

Both loaders (`agent_hub.db.migrate`, `agent_runner.store.migrate`) share one file loader:

- Files: numbered `NNNN_<name>.sql` (gapless 1..n, as today) and `<14-digit id>_<name>.sql`; sorted by version; a
  duplicate ID refused (hub step `files`, runner `migration_invalid`).
  That a numbered file is not added any more is a
  rule of the check before the merge (section 6), not of the loader, so the loader needs no baseline constant.
- Applied: the rows of `schema_version`.
  Every applied row must have a file with the same version and checksum, as
  today in both loaders, and on the hub also the same name, as today (hub `migration_checksum_mismatch`, step
  `checksum`; runner `migration_checksum_mismatch` and `migration_unknown`).
  The one exception, on the hub only, is a row that `RENUMBERED` of `agent_hub.db.migrate` names (section 6, the repair of a duplicate): it counts as the row of the file of today.
  The hub's prefix rule becomes this set
  rule.
- Pending = files whose version is not applied, in version order.
  The hub applies them in one transaction (as today),
  the runner each in its own (as today).
  Correction of 2026-12-14: a hub migration whose header holds `-- transaction: none` (an index built concurrently) runs after that transaction, outside one, and stays pending until its last statement ran (`agent_hub.db.migrate`, migration `20261214164819_routing_indexes`).
  The output line stays `applied <n>` / `unchanged <n>` / `failed <step>`
  (correction of 2026-12-10: the hub's step `files` adds `: <rule>: <file> ...`, every file that breaks the rule -
  before, a duplicate named neither of its two files; the runner's `migration_invalid` still names one file); `n`
  is what the code prints today - on the hub the number of migration files, on the runner the number applied or
  present - and no longer reads as a schema version (HUB-01 §3 is corrected accordingly).
  A pending migration below
  the highest applied ID ("late") is applied like any other and gets no line of its own.
  Which migrations are
  pending, late ones included, shows `agent-hub migrate --plan` (section 9).
- `-- requires: <stem>` headers are checked when loading: the required migration must exist in the same series and
  have a smaller ID, else the loader refuses (hub `files`, runner `migration_invalid`).
  This makes an intended
  dependency explicit and refuses the one case ID order gets wrong: a migration created before another branch's
  migration and later changed to build on it.
  The fix is `--restamp`.
- `schema_version.version` becomes `bigint`.
  This is a step of the loader, not a migration: as a numbered migration
  in release A it would make A ship a migration, and the way back from A would no longer be a plain redeploy
  (section 8); as an ID migration it would only exist after A, and every ID migration created earlier would sort and
  run before it, into an `integer` column.
  In its locked transaction the loader runs `ALTER TABLE
  <schema>.schema_version ALTER COLUMN version TYPE bigint` when the column is still `integer`: at the start when the
  table exists, also when nothing is pending and the run answers `unchanged` (hub: the owner role, which owns the
  table); a fresh hub database, which gets the table from `0001_hub.sql` as `integer`, before its first ID migration or
  at the end of the same run.
  The runner creates the table in code; it creates it as `bigint` and widens an existing
  one the same way.
  The `CHECK (version >= 1)` and the name check of the hub stay valid.
  Spec 02 §6 names the step,
  and the loader tests cover both paths (existing `integer` table, fresh database).

### 4. Order check: the histories production can have end with the schema of a fresh database

A fresh database applies all migrations in ID order.
A long-lived database applied them in batches: each release
applies its pending migrations in ID order, and a runner device that skipped releases applied several releases as one
batch.
Any split of the release sequence into consecutive batches can occur - a history is fixed by the set of
release boundaries at which its database migrated - and their number grows exponentially, so the test does not
enumerate them.
It uses what makes two histories differ: a pair of migrations `(M, L)` is *inverted* when `L` has the
smaller ID but shipped in a later release than `M`.
A fresh database runs `L` before `M`; a history runs `M` before
`L` exactly when it migrated at a boundary between their releases.

- `released.txt` per series lists each stem with the release it shipped in (`20261203101530_task_links 48`; the
  numbered files too, `0057_keeper_merging 47`, from step (0) of section 9 on, which also seeds it from the release
  commits so far and records the seed's highest release in its first line, `# seed 47`).
  Cutting a release
  starts with a pull request to develop that appends the IDs of the release - made by the release script, the only
  writer, so it does not collide - and the release is cut from the develop commit that merged it.
  Pull requests merged
  while it was open can bring further IDs into that commit, so the release check compares: every ID file of the cut
  commit must be listed in its `released.txt`; if not, the release script appends the missing IDs in a new pull
  request and the cut moves to its merge commit, until the sets are equal.
  So every shipped ID is in `released.txt` on
  develop before any database applies it.
- Test `tests/platform/migrations/test_order.py`, for each series: the reference is a fresh database with all
  migrations in ID order.
  Compared with it, each starting from the baseline:
  - (a) release after release, each batch in ID order, then the unreleased migrations: every boundary, so every
    inverted pair runs in release order at once;
  - (b) for every single boundary `k` that some inverted pair crosses: the releases up to `k` as one batch, the rest as
    one batch, so the inversions of each boundary are seen without the others;
    The test needs only the files and `released.txt`, no git history.
    Before the switch (section 7) all databases used
    number order, so older releases need no check.
- Databases that follow develop (test and staging hubs) migrate in the order develop merged the migrations.
  That order
  needs git history, which the test suite does not have; the release dry run (section 5) has a full clone and replays
  it as a third history.
  A test or staging database that diverges is recreated, it holds no data of record.
- A history with several boundaries but not all (a device that skipped twice) is not run as such.
  It differs from the
  reference only by the inverted pairs its boundaries separate; the pairs of each boundary run without the others in
  (b) and all together in (a).
  Inversions whose effects interact only in such a partial combination are the residual
  risk of the test, together with the data case below; a pair found to interact is serialized with `-- requires:`
  while it is unmerged, or fixed forward after the merge (section 8).
- The comparison is a normalized catalog snapshot: tables, columns (name, type, default, nullability - not the
  position), constraints (`pg_get_constraintdef`), indexes (`pg_get_indexdef`), functions, triggers, grants, and the
  rows of the tables a migration seeds.
  A difference, or a migration that fails to apply in one history, fails the test
  with the IDs involved.
- Column positions can differ (two late `ADD COLUMN` on one table), so nothing may depend on them:
  - code uses no `SELECT *` into a tuple and no `INSERT` without a column list; the test checks the hub and runner
    sources for both;
  - backup: export keeps writing rows in the column order of its database; restore accepts a row whose set of column
    names equals the target table's and copies it with an explicit column list (`restore.py`, `tables.py`).
    The export
    format and header do not change.
- What a schema comparison cannot see - two migrations that change the same data and give different results in
  another order - is the residual risk of every non-serializing model.
  It is covered by `-- requires:`, by the review
  (a migration that updates existing rows names the migrations it relies on) and by the data dry run (section 5).

### 5. Dry run against a copy of production

Two runs, part of the release dry run of release A (before it is deployed) and of every release dry run after it;
the dry run also replays develop's merge order (section 4):

- **Schema**: `pg_dump --schema-only` of the production hub (owner role) plus the rows of `hub.schema_version` and of
  the tables a migration seeds (`pg_dump --data-only --table ...`), restored into an empty database, then the new
  `agent-hub migrate`; its catalog snapshot (section 4) without the seeded rows must equal that of a fresh database of
  the new release.
  Without the rows of `schema_version` the run would start again at `0001_hub.sql`; the seeded rows
  are copied only so that migrations find them, and are not compared, because production changes them in normal
  operation (`metric_rollup_cursor`) - whether migrations treat real rows correctly is the data run's question.
  This
  sees the order production really applied, which an export cannot carry.
- **Data**: the latest hub export restored into a database migrated to the production release, then the new
  `agent-hub migrate` on it; every migration must apply on real rows and the hub tests' data checks must pass.

For the runner the same with the store of one platform device (`pg_dump`, schema and data).

### 6. Check before the merge (ADR-386 §2, changed findings)

`agent/migrations` (status of the CI controller and field `migrations` on the "Pull requests" page) keeps its place
and its declaration `.agent/migrations.json`, unchanged (`name`, `dir` per series - `parse_series` refuses any other
key, and the deployed checker reads the declaration of the base).
Which series use IDs says a second file of the base,
`.agent/migration-ids.json` (`{"series": ["runner", "hub"]}`, names of declared series); a reader that does not know
it ignores it, and a repository or series without it keeps numbers and every rule of ADR-386.
For a series named
there the findings become:

- `changed`: a migration of the base is modified, removed or renamed (unchanged rule), except the repair below;
- `name`: a new file that is not `<id>_<name>.sql`; a new numbered file is a `name` finding too, with the hint to run
  `scripts/new_migration.py --convert`;
- `duplicate` (the existing kind, new meaning): an ID that any ID series of the base or of the pull request already
  has - compared across all of them, so the uniqueness of section 1 holds also for a file named by hand - or that an
  open pull request with a lower number also adds (the tie-break of section 1; the other pull requests are named in
  `overlaps` as before, and the one with the lowest number is not blocked by them);
- `requires`: a required stem that is not in the same series on the base or in the pull request, or has a larger ID
  (the loader's rule of section 3).

`taken` and `gap` disappear for these series.
A late migration is no finding; the status names it as information
("applies after 20261203120000 on existing databases").
For `requires` the check reads the new migration files of a
pull request (one blob per file and head, `GET /git/blobs/{sha}` through the response cache: the same content is
never asked again, ADR-370); today it reads names only.
The order test of section 4 runs with the test suite (on the
merge result once ADR-386 §5 is built).

The new rules of this section (`name`, `duplicate`, `requires`) need the check to run.
Today it does not: the status
was not posted on the heads of #385, #454 and #470, and it is not required.
So it is a precondition of the switch
(section 7) that the CI controller posts `agent/migrations` on every open pull request of develop and that the owner
makes it a required check.
"Require branches to be up to date before merging" is not a precondition: it would force a
new head - and with it new review runs - on every base move of every pull request (ADR-497 keeps it an open point of
the owner for that reason), which is the cost this decision removes.
Without it the check still turns red within one
poll once the base takes an ID (ADR-386 §2: the base is read again on every poll), and an ID shared by two open pull
requests blocks the higher-numbered one from the start (`duplicate`).
What remains is a status computed before the
other pull request existed or was read, followed by two merges within one poll: two migrations with the same ID on
develop - the old failure, but now needing the same second instead of the same next number.

The repair of that case is the one exception to "a merged migration is never renamed", and it is one rule for IDs
and for numbers (section 7 applies it to numbered series).
It applies when develop holds two files with the same
version - with IDs in one series or in two, with numbers in one series only (hub and runner are numbered apart, so
the same number in both is normal) - and at least one of them is not released; only unreleased files move.
`released.txt` records the stem, not only the version (`0057_keeper_merging 47`), so a check can tell which of two
files with the same version a release shipped.
- **Which file keeps the version:** the released one, if there is one (as `0064_org_device_enrollment` kept 0064 in
  #495); otherwise the one the repair pull request names (by default the first merged; #514 kept the second-merged
  `0058_golden_guest_changes`, which is allowed when the pull request says so).
  For a pair in two series, the file
  that does not keep the version is in the other series, and that series is the one repaired.
- **What moves:** in the repaired series, every unreleased file on develop from the duplicate on, apart from the one
  that keeps its version, in an order that keeps every dependency between them (by default merge order; the pull
  request names the dependencies it checked).
  That may include files of other pull requests merged after the
  duplicate, as #514 moved the files of #510 with numbers.
  With IDs they take consecutive IDs greater than every ID of
  every series on develop and in the open pull requests (as `--restamp` does); with numbers they take the free numbers
  above the kept file and above every released file, so that the series is gapless (in #495 the released 0064 and
  0065 stayed, and the moved files took 0068 and 0069 after `0066_pr_missing` and `0067_web_push`).
- **References** to the moved stems - also `-- requires:` headers and lines already on develop - are rewritten.
- A released file is never moved.
  The check lets exactly such a repair through instead of `changed` (a duplicate on
  the base, only unreleased files moved, references rewritten, the result unique and, for numbers, gapless; the
  dependency order is stated by the pull request and checked by the review), and `scripts/new_migration.py --restamp
  --repair` makes it.
  A test or staging database that already applied an old version is recreated.
  On the hub it can be kept instead, with an entry in `RENUMBERED` of `agent_hub.db.migrate`: the old stem, the checksum the database applied and the stem of today.
  The next run then gives that row the version and the checksum of today and does not run the file again.
  The check of the repair above lets a moved file through with the same bytes or, in an ID series, with rewritten `-- requires:` lines alone.
  It refuses a rewritten first line, whatever a review says, so the moved file keeps the old stem there; such a file can have an entry.
  A file with a rewritten `-- requires:` line cannot have one.
  The test of the list also accepts a file whose first line names the stem of today, as that of the first entry does.
  An entry is added only when the release that moves the row has at least one other migration pending in that database: the plan does not show the moved row, so it is the pending migration that makes the release take its restore point.
  The entry stays in the list afterwards; it changes nothing in a database that holds the new version.

Two files with the same ID in different series stop no loader (each sees only its own series), and the check sees only
the new files of a pull request.
So the test suite gets a uniqueness test over all ID series of the repository: it
fails on develop right after such a pair, and the pair is repaired the same way, before the next release is cut (the
release dry run runs the test suite).
A pair that a release shipped all the same - its ID in `released.txt` - is
exempt from the test: the IDs stay as they are, both loaders work, and references to them name the series
(section 1).

The harness rules (below) and the tool allow the repair only for such a pair on develop (at least one file
unreleased, only unreleased files moved), named by the loader refusing to start, the check or the uniqueness test.

The branch keeper's renumbering (ADR-386 §3) becomes a conversion in an ID series: every new numbered migration of the
branch that the base does not have - above the base's highest number or on a number the base already uses (a branch
with hub `0070_x` on a base that has `0070_task_consumption`) - is converted by the `--convert` rule (in the branch's
order, consecutive IDs unique across series, bytes unchanged) with the existing rename and reference machinery.
Within a branch the new IDs never collide; between branches converted in the same second they can, since the keeper
converts many branches on the same base move at the switch.
The `duplicate` finding names it, and the keeper restamps
by the tie-break of section 1.
The hold rule of ADR-386 §3 changes: today nothing is renamed when two renames share an
old stem (hub and runner both `0002_quota`) or an old stem names another migration; now the files are converted
anyway (a new ID is never ambiguous) and only the references to such an old name are left to the session, named in
the keeper's notice.
The conversion stays for branches opened from an old base.
A series without
IDs keeps the renumbering of ADR-386.

Harness rules (`images/harness/RULES.md`, "Migrations and references in parallel branches") get a second case: in a
series named in `.agent/migration-ids.json` of the base, create a migration with the repository's tool where it has
one (here `scripts/new_migration.py`), otherwise name it `<UTC timestamp>_<name>.sql`; never edit, rename or remove a
migration of the base, except the repair of a duplicate ID on develop - only unreleased files move - when the platform
or the uniqueness test names it (`--restamp --repair`, with the later unreleased migrations of the series and the
references to them);
name requirements with `-- requires:`; restamp only
when the platform names a duplicate ID or a requirement.
In every other series the numbered rules stay.

### 7. Transition and open pull requests

- Two words: *release A* is the release that brings the new code (section 8); *the switch* is step 2 below, when a
  series starts to use IDs.
- The baseline is the numbered series on develop at the switch, gapless and unique.
  On 2026-12-03 after #517 develop
  holds hub 0001-0073 and runner 0001-0063.
  Nothing changes for the baseline files, their checksums or
  any reference to them.
- Order:
  1. Release A (section 8) is merged and deployed: hubs, every runner device and the CI controller run the new loader,
     checker and keeper.
     Until then the deployed checker and keeper know only numbers, so no ID migration may reach
     develop before.
     The CI controller posts `agent/migrations` on the open pull requests of develop, and the owner
     has made it a required check (section 6).
  2. A pull request adds `.agent/migration-ids.json` with `runner` and `hub` to develop; the baseline is what develop
     holds at that merge.
     From then on a new numbered migration in these series is a `name` finding; the open pull
     requests with numbered migrations at that moment (of the ones the owner named, #470, #454 and #478 have merged
     since and #482 carries none) are converted by the keeper on the next base move, or by their session with
     `scripts/new_migration.py --convert`.
     References to the old number in the branch's own lines are rewritten by
     the keeper as today.
     A converted file keeps its bytes, also a header comment that names its old number.
- Until step 2, numbered migrations keep the rules of ADR-386, with one change that applies from the merge of step
  (0) of section 9, independent of release A and the switch, because the night of #507 showed the gap: the repair
  rule of section 6 also holds for numbered series, with "number" for "ID" and "gapless" added.
  - **Released.**
    A migration is released when a hub release (for the hub series) or a runner release (for the
    runner series) shipped it.
    The record is `released.txt` of section 4, built in step (0) of section 9 for numbered
    files as well (`0057_keeper_merging 47`): it is seeded from the commits of the releases so far (release 47 was
    `f7bb5fd`) with the line `# seed 47`, and from then on the release script writes it when a release is cut
    (section 4).
    A release counts from the moment it is cut, not only when it is deployed.
    The release scripts are
    not in this repository; the owner adapts them.
    Until a release cut after step (0) is listed in `released.txt`,
    the file may lag behind; before each cut the stems of that release are appended (by the adapted script, or by hand
    in the release's pull request to develop).
  - **Repair.**
    The rule of section 6 for two files of one series, byte-identical, gapless: for example the
    released `0064_org_device_enrollment` keeps 0064 (#495), or #514 kept `0058_golden_guest_changes` and moved
    `0058_vm_cordon`, `0058_moved_target` and #510's `0059_keeper_findings` and `0060_moved_target_turn_start`.
    The
    references to the renamed files are rewritten, also in lines that are already on develop (specs, ADRs, code
    comments).
    A released migration is never renamed and its references never change; that part of the rules stays.
  - **Harness rules** (`images/harness/RULES.md`, "Migrations and references in parallel branches"): the rule "never
    edit, rename or remove a migration that is on the base branch", its "restore its exact name and bytes", and the
    rule "never change a reference to a migration ... that is on the base branch" each get this exception.
  - **Check and keeper notice.**
    The check of ADR-386 §2 does not report `changed` for exactly such a repair (a
    duplicate number on the base, only unreleased files renamed byte-identically, a gapless result), and the branch
    keeper's notice never says "undo the change and add a new migration instead" for it.
    Until a release cut after
    step (0) is listed in `released.txt` (an entry above the `# seed` release), the check cannot trust the file, so
    for a rename next to a duplicate number of the same series it keeps the kind `changed` (no contract change) with
    the text "repair of a duplicate: the review decides which files are unreleased" instead of the undo text, and the
    keeper's notice repeats that sentence; the pull request then
    names the release commits it compared with, and the review decides.
    A rename of a migration without a duplicate
    stays `changed` with the undo notice, as today.
  - **Target numbers.**
    The target numbers of a repair can be numbers the base already uses (in #514, 0059 and 0060
    belonged to #510's files, which moved too).
    The check therefore judges the numbers of a repair against the base
    without the files the repair moves, and reports no `taken`, `duplicate` or `gap` for them as long as the result
    is gapless and unique.
    The branch keeper does not renumber the files of a repair branch when the base moves; it
    names a new collision instead, and the session extends the repair.
  - **Closing sentence of the keeper notice.**
    Every keeper notice that still names a finding to fix ends today with
    the sentence "Rename only this branch's own new migrations and the references to them in this branch's own files;
    never change a migration or a reference to a migration or an ADR that is on develop" (`keeper_migrations.note`).
    On a repair branch the whole sentence is replaced by one that holds before and after `released.txt` can be
    trusted: "This branch repairs a duplicate on develop: move only unreleased migrations of the series from the
    duplicate on, keep the dependency order, and rewrite the references to them, also in lines on develop."
  - **Pull request text**: the duplicate, that no release shipped the renamed files, and the dependencies between
    them, as #495 and #514 did.
    So a repair of develop no longer needs a decision of the owner against a rule of the platform.

### 8. Rollout and the way back

- **Release A**: the new loaders (including the widening step), the tool, the order test, the changed check and
  keeper, the restore by column names, the contract change, and the docs and CONTRIBUTING.md (pull requests 0 to 4 of
  section 9), so the rules are documented before the switch.
  No migration freeze is needed for it: numbered migrations
  keep merging under ADR-386 until the switch.
  - Way back to the previous release, when A ships no numbered migration the previous release lacks: a plain
    redeploy.
    The old loaders read a `bigint` version like an `integer`, the rows are unchanged, and an export of A
    restores into the previous release (same header, same row format).
  - When A does ship such a migration: the way back of every release with a migration, below (for the hub the
    restore point of [ADR-618](618-platform-release-in-minutes.md) §1 instead of the export restore, fix-forward for
    the runner).
- **Release B** and later: the first ID migrations.
  - Way back from B to A, or from any release to an older one: not a redeploy - the older loader refuses an applied
    ID it has no file for (runner `migration_unknown`, hub set rule), exactly as it refuses an unknown number today.
  - Hub: the release runbook takes an export right before `agent-hub migrate` of each release.
    The way back restores
    that export into an empty database migrated by the older release (its header lists the older release's
    checksums, so `_check_schema` accepts it); events after the export are lost as with every restore today.
    (Replaced by [ADR-618](618-platform-release-in-minutes.md) §1: a physical restore point, taken only when the
    release has a pending migration.)
  - Runner: the store is forward-only as today; the way back is a fix-forward release (a new migration that undoes the
    change) or, for a device store, a new store (runbook of the runner).
- Merging ID migrations to develop is allowed once step 2 of section 7 is done.
  A runner device that skips releases
  applies several releases as one batch; histories (a) and (b) of the order test cover its boundaries, within the
  residual risk named in section 4.
- A divergence found before the merge (order test on a pull request) is fixed in the branch: `--restamp` or a
  `-- requires:` header on the branch's own unmerged migration.
  A divergence found after the merge (order test on
  develop, release dry run) cannot change a merged file - a rename is a `changed` finding and a new header changes the
  checksum.
  It is fixed forward: a new migration that brings both orders to the same schema (for example one that
  sets the disputed default or constraint explicitly), merged before the release that would ship the divergence.

### 9. What changes where

- `src/agent_hub/db/migrate.py`, `src/agent_runner/store/migrate.py`, shared file loader; tests of both
  (`tests/platform/hub/db/test_migrate.py`, `tests/platform/runner/test_store.py`: gap tests become ID tests; the
  count tests via `len(load_migrations())` stay valid).
- `src/agent_hub/backup/restore.py` and `tables.py`: restore by column names (section 4), with tests.
- `scripts/new_migration.py`, `released.txt` per series, `tests/platform/migrations/test_order.py` and the uniqueness
  test of IDs across series (section 6).
- `agent_runner.github.migration_numbers` (`.agent/migration-ids.json`, findings of section 6, blob reads),
  `agent_runner.ci.migrations`, `agent_runner.github.keeper_migrations` (conversion and restamp by the tie-break).
- Contract `contracts/requests/objects.json` `migration_check`: `version` loses its `maximum: 9999`, the finding kind
  `requires` and the field `late` are added.
  `free` (an integer or null, "the number the file has to take") holds in an
  ID series a suggested ID for `name` and `duplicate` (greater than every ID of the base, of the pull request and of
  the other pull requests that share the ID, as the tie-break of section 1 needs) and null for `changed` and
  `requires`.
  A strict older client would refuse a 14-digit version or a new kind, so this is not
  additive: a `contracts/changes/` note, rollout hub and web client first, agent tool with them, runners last; until a
  runner runs A it sends no ID (it has none to send).
- Web: `web/src/core/pulls/checks.ts` (the strict check of `migration_check`: `MIGRATION_CODES`, `isVersion`, the
  keys) and `view.ts` (texts of the findings).
- Release scripts: the counting check "migrations in the image" compares counts; it becomes a comparison of sets:
  `agent-hub migrate --plan` (read-only, owner role) prints `plan <applied> <pending>`, and `--plan --list` the pending
  versions one per line, late ones marked (versions are not secrets); the release checks that every applied version is
  in the image and that the image's versions are applied plus pending.
  The release script also opens the
  `released.txt` pull request (section 4) and replays develop's merge order in the dry run (section 5).
- Docs: `docs/platform/spec/02-data-model.md` §6, `spec/05-runner.md` (branch keeper), `spec/16-ci-runners.md`
  (the check), `decisions/DR-01.md` (restore by column names instead of column order), `decisions/HUB-01.md` (§1 next
  number, §3 step `files` and the meaning of `n`), the agent guide (`src/agent_platform/guide.md`, ADR-492) and its
  copies, `CONTRIBUTING.md`, `images/harness/RULES.md`, runbooks `hub-operation.md`, `export-restore.md` (export before
  each migrate) and `local-development-and-tests.md`; ADR-027 §5 and ADR-386 get "Superseded for ID series by ADR-504".

Built in this order, one pull request each, as the owner set it on 2026-12-03: (1) the shared file loader of hub
and runner, the widening to `bigint`, the `requires` checks and `scripts/new_migration.py` with `--convert` and
`--restamp`, with tests (#526); (3) check, keeper conversion, contract, web, harness rules; (0) the repair exception
for numbered series of section 7 (`released.txt` with the numbered files seeded from the release commits so far,
harness rules, `changed` finding with the interim repair text, the target numbers of a repair in the check, no keeper
renumbering of a repair branch, the keeper notice and its closing sentence, the notes "Amended by ADR-504 §7" in
ADR-027 §5, ADR-386 §1 to §4 and ADR-497 step 4b, with tests) right after the check it changes, because develop can
break the same way again any night before the switch; (2) restore by column names, order test; (4) docs and
CONTRIBUTING.md. (0) to (4) together form release A; the pull request with `.agent/migration-ids.json` (the switch)
follows its deployment.

## Consequences

- No branch renames a migration because another branch merged first, and no base move forces a new head; reviewed
  heads stay valid.
  The renames left are the restamp of an unmerged file after a duplicate second, which needs a new
  head and new review runs like any change, and the rare repair of an unreleased duplicate on develop (section 6).
- A migration's name is fixed when it is created; references to merged migrations never change, apart from the
  repair of an unreleased duplicate (section 6).
- Existing databases may apply a migration after newer ones.
  The order test checks every release boundary on its own
  and all together, the schema dry run checks production itself, and a real dependency is declared with
  `-- requires:`; inversions that interact only in a partial combination of boundaries remain a named residual risk.
- Other repositories and series keep their numbers until they name a series in `.agent/migration-ids.json`.
- A duplicate number or ID on develop that no release shipped is repaired by a rename that the platform's rules allow;
  no session has to choose between a broken develop and a rule of the platform, as #507 had to.
- The merge protection depends on `agent/migrations` being posted and required - a precondition of the switch, not
  yet in force.
  Without "up to date before merging", two merges within one poll with the same second can still break
  develop; the fix is then one repair pull request (section 6).
- The baseline, the checksums, `schema_version` (apart from the column type), the export format and goldens stay as
  they are; restore matches columns by name.
- "Which migrations does this database have?" is answered by the set of versions in `schema_version`, not by one
  number; operators and the release scripts use `agent-hub migrate --plan`.
