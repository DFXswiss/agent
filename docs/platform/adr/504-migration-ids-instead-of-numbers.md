# ADR-504: Migration IDs instead of sequence numbers - every migration gets a unique, sortable ID when it is created

Status: Proposed (2026-12-02). Supersedes ADR-027 §5 (a later migration takes the next free number) and ADR-386
sections 1, 3 and 4 once accepted; ADR-386 section 2 (the check before the merge) stays with changed findings
(section 6 below).

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19)
- Deviates from DESIGN.md: no
- Summary: Hub and runner migrations stop using the gapless numbers `NNNN_<name>.sql`. A new migration is named `<UTC timestamp>_<name>.sql` (`20261203101530_task_links.sql`) when it is created, so two branches practically never pick the same name, and a merged name never changes. Hub and runner record the set of applied IDs and apply every missing one in ID order; checksums stay, an applied migration never changes. `version` stays the key of `schema_version` (widened to `bigint`), so the existing numbered files (hub 0001-0070, runner 0001-0062 on 2026-12-03) remain unchanged as the baseline and still sort first. The risk that ADR-386 named against this model - an existing database applies a late migration after newer ones - is checked, not assumed away: a test replays release histories (every release boundary alone and all together, and develop's merge order) and compares their schema with a fresh database, and the release dry run does the same against a schema copy of production. A migration that needs another one says so in a `-- requires:` header

## Context

The numbering of ADR-027 §5 and ADR-386 requires the versions 1..n without a gap or a duplicate. With many branches
in parallel and several people and sessions merging, every branch with a migration races every other one for the next
number. ADR-386 tried to catch this before the merge (status `agent/migrations`) and to renumber the losing branch
(branch keeper). In practice it did not hold:

- 2026-12-01: runner `0049` twice (#320, #370), fixed by #380 - the reason for ADR-386.
- 2026-12-02 morning: hub `0061` three times, fixed by #467.
- 2026-12-02 evening: hub `0064_device_vm_queue` (#462) next to `0064_org_device_enrollment`, which production had
  already applied with release 47, and `0066` twice (#415, #465). #495 renumbers them; while it was open `0067_web_push`
  landed on develop, so #495 itself had to move from 0067/0068 to 0068/0069.
- Every time the hub of develop would not start (`failed files`), release 48 was blocked and the hub tests that
  migrate a database failed on develop.
- 2026-12-03 night: runner `0058` three times (`0058_golden_guest_changes` #491, `0058_vm_cordon` #487,
  `0058_moved_target` #497) next to `0059_keeper_findings` and `0060_moved_target_turn_start`; no runner of develop
  starts (`migration_invalid`) until one pull request renumbers five files.
- On 2026-12-02 at 22:15 UTC, 17 open pull requests carried numbered migrations: hub 0062 (#440), 0064 (#385, #431,
  #432), 0067 (#384, #392, #433, #454, #477), 0068 (#384, #455, #470); runner 0057 (#431, taken), 0058 (#384, #392,
  #433, #458, #463, #470, #487, #491). Whatever order they merge in, all but one per number must be renumbered, and
  every renumbering rewrites references in specs, contracts and tests (#495 touched five files for two renames).

The cause is the model, not its enforcement: a number that means "the next one" is only known at merge time, but it is
written into the file name, the references and the reviewed head long before.

What the current model relies on (ADR-386 "What relies on the gapless series"), and what becomes of it:

- `hub.schema_version` / `runner.schema_version (version int PK, name, checksum, applied_at)` - kept, `version` widens
  to `bigint` (section 3).
- Checksums of applied files (`migration_checksum_mismatch`) - kept unchanged.
- Hub: applied rows must be the prefix 1..k of the files (`pending`) - becomes a set rule.
- Runner: an applied version the code does not know is refused (`migration_unknown`) - kept unchanged.
- Backup: the export header lists the checksums `ORDER BY version`; restore requires the same list on the target -
  kept (same set, same ID order, same list). Restore also requires each row's columns in the target table's column
  order (`restore.py` `_Copier`, `tables.py` `schema_tables`); that changes to the set of column names (section 4).
- Two separate series, deployed apart - kept.

## Options compared

| Model | How parallel migrations are handled | Consequence for us |
|---|---|---|
| **Our numbers (ADR-027/386)** | Gapless `NNNN`; collision refused, the later branch renames | The race above. Renames after review invalidate reviewed heads and rewrite references. |
| **Flyway, default** (`outOfOrder=false`) | Versioned files, history table with checksums and `installed_rank`; a pending version lower than the highest applied one is refused at validation | Same serialization as today, only with other names: the later branch must take a higher version before it can deploy. |
| **Flyway `outOfOrder=true`** | Same, but a late lower version is applied after the higher ones; checksums validated | No race. Existing databases may apply in another order than a fresh one; Flyway leaves the check to the team. |
| **Rails** (timestamp versions) | `schema_migrations` holds the set of applied versions; `db:migrate` applies every missing version in version order, also one older than the newest applied | No race, simple. No checksums; ordering risk as above. The conflict on `schema.rb` serves as a manual signal. |
| **golang-migrate** (timestamps or sequence) | Stores only the current version and a dirty flag; a migration below the current version is never applied (silently skipped) | Unusable with parallel branches unless serialized again - the failure mode is a missing table in production. |
| **Alembic** (revision graph) | Each revision names its `down_revision`; two branches from the same parent are two heads. `upgrade head` refuses them; `alembic merge` writes a merge revision that orders them, or `upgrade heads` applies both branches without an order between them | With merge revisions: order explicit, but the merge revision is again a step after the other merge, and two parallel merge revisions collide. With `upgrade heads`: no race, but the same unchecked ordering risk as Rails. |
| **Django** (dependencies) | Each migration lists its dependencies; two leaf nodes in an app are a conflict, `makemigrations --merge` writes a merge migration; applied set in `django_migrations` | As Alembic with merge revisions. `django-linear-migrations` even forces a git conflict (`max_migration.txt`) to serialize on purpose. |

Two families: models that **serialize** (Flyway default, Alembic and Django with merge revisions, our numbers) need an
action after every other merge - exactly what failed four times. Models that **do not serialize** (Rails, Flyway
`outOfOrder`, Alembic `upgrade heads`) never collide but accept that an existing database may apply a late migration
after newer ones. ADR-386 rejected the second family for that reason. It is a real risk, but a checkable one for us:
our long-lived databases migrate at fixed points (a hub release, a runner release), so the histories that can occur in
production are known (section 4). What Alembic and Django add over Rails - declared dependencies - this decision takes
as an optional `-- requires:` header, without making every migration name its parent.

## Decision

### 1. ID and file name

- A migration is `<id>_<name>.sql` with `id` = the UTC time of its creation `YYYYMMDDHHMMSS` (14 digits) and `name`
  as today (`[a-z0-9_]{1,64}`). Example: `20261203101530_task_links.sql`.
- The ID is the `version` of `schema_version`. The baseline numbers (section 7) are below 10000, every ID is above
  it, so the series stays one ordered sequence without renaming a single file.
- IDs are unique across all series of a repository, not only within one: the tool takes an ID greater than every ID of
  every series on the branch, several migrations created in one run get consecutive IDs, and the check before the merge
  refuses an ID that any series of the base or the pull request already has (`duplicate`, section 6), also for a file
  named by hand. A loader sees only its own series; the check is what enforces the rule across series. So a stem
  (`20261203101530_task_links`) names exactly one migration, also when hub and runner each get a migration of the same
  name. References still say which series ("hub migration `20261203101530_task_links`").
- Two branches can still pick the same second. That is rare, not impossible: the loader refuses a duplicate ID (hub
  `failed files`, runner `migration_invalid`), and the check before the merge names it (`duplicate`) together with the
  other open pull requests that use the same ID (section 6). The branch that is not merged yet restamps its file
  (`--restamp`, a rename of an unmerged file); that is the only rename this model can ever need.
- Since a merged migration is never renamed, a reference to it never needs a rewrite.

### 2. The tool to create a migration

`scripts/new-migration <series> <name> [--requires <stem>...]` (series from `.agent/migrations.json`):

- writes `<dir>/<id>_<name>.sql` with a header `-- <id>_<name>: <one line purpose>` and, if given, one line
  `-- requires: <stem>` per requirement;
- `--convert <file>...` renames numbered migrations of the branch that are not on the base to IDs, in their order,
  with consecutive IDs (bytes unchanged, so the checksum stays), for the transition (section 7);
- `--restamp <file>` gives a new ID to a migration of the branch that is not on the base (duplicate ID, or a
  requirement on a migration with a larger ID, section 3);
- refuses to touch a file that is on the base branch.

IDs apply only to the series a repository switches on (section 6, `.agent/migration-ids.json`); every other declared
series, in this or another repository, keeps the numbers and ADR-386. A repository that switches a series on without
such a script names its files by the same rule, and its loader must accept IDs first; the check does not depend on
the script.

### 3. Applying: the set of applied IDs, missing ones in ID order

Both loaders (`agent_hub.db.migrate`, `agent_runner.store.migrate`) share one file loader:

- Files: numbered `NNNN_<name>.sql` (gapless 1..n, as today) and `<14-digit id>_<name>.sql`; sorted by version; a
  duplicate ID refused (hub step `files`, runner `migration_invalid`). That a numbered file is not added any more is a
  rule of the check before the merge (section 6), not of the loader, so the loader needs no baseline constant.
- Applied: the rows of `schema_version`. Every applied row must have a file with the same version, name and checksum
  (hub `migration_checksum_mismatch`, step `checksum`; runner `migration_checksum_mismatch` and `migration_unknown` as
  today). The hub's prefix rule becomes this set rule.
- Pending = files whose version is not applied, in version order. The hub applies them in one transaction (as today),
  the runner each in its own (as today). The output line stays `applied <n>` / `unchanged <n>` / `failed <step>`; a
  pending migration below the highest applied ID ("late") is applied like any other and gets no line of its own.
  Which migrations are pending, late ones included, shows `agent-hub migrate --plan` (section 9).
- `-- requires: <stem>` headers are checked when loading: the required migration must exist in the same series and
  have a smaller ID, else the loader refuses (hub `files`, runner `migration_invalid`). This makes an intended
  dependency explicit and refuses the one case ID order gets wrong: a migration created before another branch's
  migration and later changed to build on it. The fix is `--restamp`.
- `schema_version.version` becomes `bigint`. This is a step of the loader, not a migration (a migration would need an
  ID and run after ID migrations created earlier): in its locked transaction, after the numbered pending files and
  before the first ID migration, the loader runs `ALTER TABLE <schema>.schema_version ALTER COLUMN version TYPE bigint`
  when the column is still `integer` (hub: the owner role, which owns the table; a fresh hub database gets the table
  from `0001_hub.sql` as `integer` and is widened in the same run; a hub with nothing pending is widened too, before
  the run answers `unchanged`). The runner creates the table in code; it creates it
  as `bigint` and widens an existing one the same way. The `CHECK (version >= 1)` and the name check of the hub stay
  valid. Spec 02 §6 names the step, and the loader tests cover both paths (existing `integer` table, fresh database).

### 4. Order check: the histories production can have end with the schema of a fresh database

A fresh database applies all migrations in ID order. A long-lived database applied them in batches: each release
applies its pending migrations in ID order, and a runner device that skipped releases applied several releases as one
batch. Any split of the release sequence into consecutive batches can occur - a history is fixed by the set of
release boundaries at which its database migrated - and their number grows exponentially, so the test does not
enumerate them. It uses what makes two histories differ: a pair of migrations `(M, L)` is *inverted* when `L` has the
smaller ID but shipped in a later release than `M`. A fresh database runs `L` before `M`; a history runs `M` before
`L` exactly when it migrated at a boundary between their releases.

- `released.txt` per series lists each ID with the release it shipped in (`20261203101530 48`). The release script
  appends the IDs of a release when the release is cut; it is the only writer, so the file does not collide.
- Test `tests/platform/migrations/test_order.py`, for each series: the reference is a fresh database with all
  migrations in ID order. Compared with it, each starting from the baseline:
  - (a) release after release, each batch in ID order, then the unreleased migrations: every boundary, so every
    inverted pair runs in release order at once;
  - (b) for every single boundary `k` that some inverted pair crosses: the releases up to `k` as one batch, the rest as
    one batch, so the inversions of each boundary are seen without the others;
  - (c) develop's merge order: the migrations in the order of the first-parent commits of develop that added them
    (databases that follow develop, such as test and staging hubs).
  Before the cutover all databases used number order, so older releases need no check.
- A history with several boundaries but not all (a device that skipped twice) is not run as such. It differs from the
  reference only by the inverted pairs its boundaries separate; the pairs of each boundary run without the others in
  (b) and all together in (a). Inversions whose effects interact only in such a partial combination are the residual
  risk of the test, together with the data case below; a pair found to interact is serialized with `-- requires:`.
- The comparison is a normalized catalog snapshot: tables, columns (name, type, default, nullability - not the
  position), constraints (`pg_get_constraintdef`), indexes (`pg_get_indexdef`), functions, triggers, grants, and the
  rows of the tables a migration seeds. A difference, or a migration that fails to apply in one history, fails the test
  with the IDs involved.
- Column positions can differ (two late `ADD COLUMN` on one table), so nothing may depend on them:
  - code uses no `SELECT *` into a tuple and no `INSERT` without a column list; the test checks the hub and runner
    sources for both;
  - backup: export keeps writing rows in the column order of its database; restore accepts a row whose set of column
    names equals the target table's and copies it with an explicit column list (`restore.py`, `tables.py`). The export
    format and header do not change.
- What a schema comparison cannot see - two migrations that change the same data and give different results in
  another order - is the residual risk of every non-serializing model. It is covered by `-- requires:`, by the review
  (a migration that updates existing rows names the migrations it relies on) and by the data dry run (section 5).

### 5. Dry run against a copy of production

Two runs, both part of the cutover pull request and of every release dry run after it:

- **Schema**: `pg_dump --schema-only` of the production hub (owner role) plus the rows of `hub.schema_version` and of
  the tables a migration seeds (`pg_dump --data-only --table ...`), restored into an empty database, then the new
  `agent-hub migrate`; its catalog snapshot (section 4) without the seeded rows must equal that of a fresh database of
  the new release. Without the rows of `schema_version` the run would start again at `0001_hub.sql`; the seeded rows
  are copied only so that migrations find them, and are not compared, because production changes them in normal
  operation (`metric_rollup_cursor`) - whether migrations treat real rows correctly is the data run's question. This
  sees the order production really applied, which an export cannot carry.
- **Data**: the latest hub export restored into a database migrated to the production release, then the new
  `agent-hub migrate` on it; every migration must apply on real rows and the hub tests' data checks must pass.

For the runner the same with the store of one platform device (`pg_dump`, schema and data).

### 6. Check before the merge (ADR-386 §2, changed findings)

`agent/migrations` (status of the CI controller and field `migrations` on the "Pull requests" page) keeps its place
and its declaration `.agent/migrations.json`, unchanged (`name`, `dir` per series - `parse_series` refuses any other
key, and the deployed checker reads the declaration of the base). Which series use IDs says a second file of the base,
`.agent/migration-ids.json` (`{"series": ["runner", "hub"]}`, names of declared series); a reader that does not know
it ignores it, and a repository or series without it keeps numbers and every rule of ADR-386. For a series named
there the findings become:

- `changed`: a migration of the base is modified, removed or renamed (unchanged rule);
- `name`: a new file that is not `<id>_<name>.sql`; a new numbered file is a `name` finding too, with the hint to run
  `scripts/new-migration --convert`;
- `duplicate` (the existing kind, new meaning): an ID that any ID series of the base or of the pull request already
  has - compared across all of them, so the uniqueness of section 1 holds also for a file named by hand; other open
  pull requests with the same ID are named as before (`overlaps`);
- `requires`: a required stem that is not in the same series on the base or in the pull request, or has a larger ID
  (the loader's rule of section 3).

`taken` and `gap` disappear for these series. A late migration is no finding; the status names it as information
("applies after 20261203120000 on existing databases"). For `requires` the check reads the new migration files of a
pull request (one blob per file and head, `GET /git/blobs/{sha}` through the response cache: the same content is
never asked again, ADR-370); today it reads names only. The order test of section 4 runs with the test suite (on the
merge result once ADR-386 §5 is built).

The branch keeper's renumbering (ADR-386 §3) becomes a conversion in an ID series: every new numbered migration of the
branch that the base does not have - above the base's highest number or on a number the base already uses, such as
#454's `0070_context_start_failures` next to develop's `0070_task_consumption` - is converted by the `--convert` rule
(in the branch's order, consecutive IDs unique across series, bytes unchanged) with the existing rename and reference
machinery; since the IDs are unique across series, the hold rule for equal names in two series no longer triggers.
The conversion stays for branches opened from an old base. A series without IDs keeps the renumbering of ADR-386.

Harness rules (`images/harness/RULES.md`, "Migrations and references in parallel branches") get a second case: in a
series named in `.agent/migration-ids.json` of the base, create a migration with the repository's tool where it has
one (here `scripts/new-migration`), otherwise name it `<UTC timestamp>_<name>.sql`; never edit, rename or remove a
migration of the base; name requirements with `-- requires:`; restamp only when the platform names a duplicate ID or
a requirement. In every other series the numbered rules stay.

### 7. Transition and open pull requests

- The baseline is the numbered series on develop when the cutover takes effect (step 2 below). On 2026-12-03 that
  would be hub 0001-0070 and runner 0001-0062, once the pending renumbering of the three runner 0058 files has merged.
  Nothing changes for the baseline files, their checksums or any reference to them.
- Order of the cutover:
  1. Release A (section 8) is merged and deployed: hubs, every runner device and the CI controller run the new loader,
     checker and keeper. Until then the deployed checker and keeper know only numbers, so no ID migration may reach
     develop before.
  2. A pull request adds `.agent/migration-ids.json` with `runner` and `hub` to develop; the baseline is what develop
     holds at that merge. From then on a new numbered migration in these series is a `name` finding; the open pull
     requests with numbered migrations (among them #470 with hub 0071 and runner 0063, and #454 with hub 0070; #482 and
     #478 carry none on their current heads) are converted by the keeper on the next base move, or by their session
     with `scripts/new-migration --convert`. References to the old number in the branch's own lines are rewritten by
     the keeper as today. A converted file keeps its bytes, also a header comment that names its old number.
- Until step 2, numbered migrations keep the rules of ADR-386; collisions of that time are fixed as today.

### 8. Rollout and the way back

- **Release A** (cutover): the new loaders (including the widening step), the tool, the order test, the changed check
  and keeper, the restore by column names, the contract change, docs. No migration freeze is needed for it: numbered
  migrations keep merging under ADR-386 until step 2 of section 7.
  - Way back to the previous release, when A ships no numbered migration the previous release lacks: a plain
    redeploy. The old loaders read a `bigint` version like an `integer`, the rows are unchanged, and an export of A
    restores into the previous release (same header, same row format).
  - When A does ship such a migration: the way back of every release with a migration, below (export restore for the
    hub, fix-forward for the runner).
- **Release B** and later: the first ID migrations.
  - Way back from B to A, or from any release to an older one: not a redeploy - the older loader refuses an applied
    ID it has no file for (runner `migration_unknown`, hub set rule), exactly as it refuses an unknown number today.
  - Hub: the release runbook takes an export right before `agent-hub migrate` of each release. The way back restores
    that export into an empty database migrated by the older release (its header lists the older release's
    checksums, so `_check_schema` accepts it); events after the export are lost as with every restore today.
  - Runner: the store is forward-only as today; the way back is a fix-forward release (a new migration that undoes the
    change) or, for a device store, a new store (runbook of the runner).
- Merging ID migrations to develop is allowed once step 2 of section 7 is done. A runner device that skips releases
  applies several releases as one batch; histories (a) and (b) of the order test cover its boundaries, within the
  residual risk named in section 4.
- If the order test or the dry run finds a divergence that `--restamp` or `--requires` cannot fix, the fallback inside
  this model is to serialize just that pair: the later migration requires the earlier one.

### 9. What changes where

- `src/agent_hub/db/migrate.py`, `src/agent_runner/store/migrate.py`, shared file loader; tests of both
  (`tests/platform/hub/db/test_migrate.py`, `tests/platform/runner/test_store.py`: gap tests become ID tests; the
  count tests via `len(load_migrations())` stay valid).
- `src/agent_hub/backup/restore.py` and `tables.py`: restore by column names (section 4), with tests.
- `scripts/new-migration`, `released.txt` per series, `tests/platform/migrations/test_order.py`.
- `agent_runner.github.migration_numbers` (`.agent/migration-ids.json`, findings of section 6, blob reads),
  `agent_runner.ci.migrations`, `agent_runner.github.keeper_migrations` (conversion).
- Contract `contracts/requests/objects.json` `migration_check`: `version` loses its `maximum: 9999`, a finding kind
  `requires` and a field `late` are added. A strict older client would refuse a 14-digit version or the new kind, so
  this is not additive: a `contracts/changes/` note, rollout hub and web client first, agent tool with them, runners
  last; until a runner runs A it sends no ID (it has none to send).
- Web: `web/src/core/pulls/view.ts` (texts of the findings).
- Release scripts: the counting check "migrations in the image" compares counts; it becomes a comparison of sets:
  `agent-hub migrate --plan` (read-only, owner role) prints `plan <applied> <pending>`, and `--plan --list` the pending
  versions one per line, late ones marked (versions are not secrets); the release checks that every applied version is
  in the image and that the image's versions are applied plus pending. The release script also appends `released.txt`.
- Docs: `docs/platform/spec/02-data-model.md` §6, `docs/platform/agents.md` and its copies, `CONTRIBUTING.md`,
  `images/harness/RULES.md`, runbooks `hub-operation.md`, `export-restore.md` (export before each migrate) and
  `local-development-and-tests.md`; ADR-027 §5 and ADR-386 get "Superseded ... by ADR-504".

Built in this order, one pull request each: (1) loaders, widening, restore by column names, tests; (2) tool,
`released.txt`, order test; (3) check, keeper conversion, contract, web, harness rules; (4) docs and CONTRIBUTING.md.
(1) to (3) together form release A; the pull request with `.agent/migration-ids.json` follows its deployment.

## Consequences

- No branch ever renames a migration because another branch merged first; reviewed heads stay valid. The only rename
  left is the restamp of an unmerged file after a duplicate second.
- A migration's name is fixed when it is created; references to merged migrations never change.
- Existing databases may apply a migration after newer ones. The order test checks every release boundary on its own
  and all together, the schema dry run checks production itself, and a real dependency is declared with
  `-- requires:`; inversions that interact only in a partial combination of boundaries remain a named residual risk.
- Other repositories and series keep their numbers until they name a series in `.agent/migration-ids.json`.
- The baseline, the checksums, `schema_version` (apart from the column type), the export format and goldens stay as
  they are; restore matches columns by name.
- "Which migrations does this database have?" is answered by the set of versions in `schema_version`, not by one
  number; operators and the release scripts use `agent-hub migrate --plan`.
