# ADR-504: Migration IDs instead of sequence numbers - every migration gets a unique, sortable ID when it is created

Status: Proposed (2026-12-02). Supersedes ADR-386 sections 1, 3 and 4 once accepted; section 2 (the check before the
merge) stays and changes its findings (section 6 below).

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19)
- Deviates from DESIGN.md: no
- Summary: Hub and runner migrations stop using the gapless numbers `NNNN_<name>.sql`. A new migration is named `<UTC timestamp>_<name>.sql` (`20261203101530_task_links.sql`) by a tool when it is created, so two branches never pick the same name. Hub and runner record the set of applied IDs and apply every missing one in ID order; checksums stay, an applied migration never changes. `version` stays the key of `schema_version` (widened to `bigint`), so the existing numbered files (hub 0001-0070, runner 0001-0062 on 2026-12-03) remain unchanged as the baseline and still sort first. The risk that ADR-386 named against this model - existing databases apply a late migration in another order than a fresh one - is checked, not assumed away: a test compares the schema of "last release, then the pending migrations" with "all migrations in ID order", and the release dry run does the same against a copy of production. A migration that needs another one says so in a `-- requires:` header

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
- On 2026-12-02 at 22:15 UTC, 17 open pull requests carry numbered migrations: hub 0062 (#440), 0064 (#385, #431,
  #432), 0067 (#384, #392, #433, #454, #477), 0068 (#384, #455, #470); runner 0057 (#431, taken), 0058 (#384, #392,
  #433, #458, #463, #470, #487, #491). Whatever order they merge in, all but one per number must be renumbered, and
  every renumbering rewrites references in specs, contracts and tests (#495 touched five files for two renames).

The cause is the model, not its enforcement: a number that means "the next one" is only known at merge time, but it is
written into the file name, the references and the reviewed head long before.

What the current model relies on (ADR-386 "What relies on the gapless series"), and what this decision keeps:

- `hub.schema_version` / `runner.schema_version (version int PK, name, checksum, applied_at)` - kept, `version` widens
  to `bigint`.
- Checksums of applied files (`migration_checksum_mismatch`) - kept unchanged.
- Hub: applied rows must be the prefix 1..k of the files (`pending`) - becomes a set rule.
- Runner: an applied version the code does not know is refused (`migration_unknown`) - kept unchanged.
- Backup: the export header lists the checksums `ORDER BY version`; restore requires the same list on the target -
  kept unchanged (same set, same ID order, same list).
- Two separate series, deployed apart - kept.

## Options compared

| Model | How parallel migrations are handled | Consequence for us |
|---|---|---|
| **Our numbers (ADR-027/386)** | Gapless `NNNN`; collision refused, the later branch renames | The race above. Renames after review invalidate reviewed heads and rewrite references. |
| **Flyway, default** (`outOfOrder=false`) | Versioned files, history table with checksums and `installed_rank`; a pending version lower than the highest applied one is refused ("resolved migration not applied") | Same serialization as today, only with other names: the later branch must take a higher version before it can deploy. |
| **Flyway `outOfOrder=true`** | Same, but a late lower version is applied after the higher ones; checksums validated | No race. Existing databases may apply in another order than a fresh one; Flyway leaves the check to the team. |
| **Rails** (timestamp versions) | `schema_migrations` holds the set of applied versions; `db:migrate` applies every missing version in version order, also one older than the newest applied | No race, simple. No checksums; ordering risk as above. The conflict on `schema.rb` serves as a manual signal. |
| **golang-migrate** (timestamps or sequence) | Stores only the current version and a dirty flag; a migration below the current version is never applied (silently skipped) | Unusable with parallel branches unless serialized again - the failure mode is a missing table in production. |
| **Alembic** (revision graph) | Each revision names its `down_revision`; two branches from the same parent are two heads, `upgrade head` refuses, `alembic merge` writes a merge revision | Order is explicit, no divergence. But the merge revision is again a step that must happen after the other merge, and two parallel merge revisions are a new collision. |
| **Django** (dependencies) | Each migration lists its dependencies; two leaf nodes in an app are a conflict, `makemigrations --merge` writes a merge migration; applied set in `django_migrations` | As Alembic. `django-linear-migrations` even forces a git conflict (`max_migration.txt`) to serialize on purpose. |

Two families: models that **serialize** (Flyway default, Alembic, Django, our numbers) need an action after every
other merge - exactly what failed three times. Models that **do not serialize** (Rails, Flyway `outOfOrder`) never
collide but accept that an existing database may apply a late migration after newer ones. ADR-386 rejected the second
family for that reason. It is a real risk, but a checkable one for us: our databases migrate at fixed points (a hub
release, a runner release), so the orders that can occur in production are known (section 4).

## Decision

### 1. ID and file name

- A migration is `<id>_<name>.sql` with `id` = the UTC time of its creation `YYYYMMDDHHMMSS` (14 digits) and `name`
  as today (`[a-z0-9_]{1,64}`). Example: `20261203101530_task_links.sql`.
- The ID is the `version` of `schema_version`. The baseline numbers (section 7) are smaller than any timestamp, so
  the series stays one ordered sequence without renaming a single file.
- IDs are unique per series. Two files with the same ID are refused by the loader (`failed files`) and by the check
  before the merge. A collision would need the same second in two branches; the tool also refuses an ID that is not
  greater than every ID of the branch (protects against a wrong clock and keeps "created later" = "sorts later").
- References in specs, ADRs, contracts and code name the full stem (`20261203101530_task_links`). Since a merged
  migration is never renamed again, a reference never needs a rewrite.

### 2. The tool to create a migration

`scripts/new-migration <series> <name> [--requires <stem>...]` (series from `.agent/migrations.json`, so it works for
hub and runner and for any repository that declares series):

- writes `<dir>/<id>_<name>.sql` with a header `-- <id>_<name>: <one line purpose>` and, if given, one line
  `-- requires: <stem>` per requirement;
- `--convert <file>` renames a numbered migration of the branch that is not on the base to an ID (bytes unchanged,
  so its checksum stays), for the transition (section 7);
- `--restamp <file>` gives a new ID to a migration of the branch that is not on the base, for the case of section 3;
- refuses to touch a file that is on the base branch.

### 3. Applying: the set of applied IDs, missing ones in ID order

Both loaders (`agent_hub.db.migrate`, `agent_runner.store.migrate`) share one file loader:

- Files: names `NNNN_<name>.sql` only up to the baseline of the series (section 7; a numbered file above it is
  refused, and the numbered files stay gapless 1..baseline) and `<14-digit id>_<name>.sql`; sorted by ID; duplicate
  IDs refused.
- Applied: the rows of `schema_version`. Every applied row must have a file with the same ID, name and checksum
  (`migration_checksum_mismatch`; the runner keeps `migration_unknown` for an ID without file). The hub's prefix rule
  becomes this set rule.
- Pending = files whose ID is not applied, in ID order. The hub applies them in one transaction (as today), the runner
  each in its own (as today). The output line stays `applied <n>` / `unchanged <n>` / `failed <step>`.
- A pending migration with an ID below the highest applied ID is "late". It is applied like any other; the line of the
  run does not change, the hub log names the late IDs (no value of the configuration, no database text).
- `-- requires: <stem>` headers are checked when loading: the required migration must exist in the series and have a
  smaller ID, else `failed files`. This makes an intended dependency explicit and refuses the one case ID order gets
  wrong: a branch whose migration was created before another branch's migration and was later changed to build on it.
  The fix is `--restamp` (allowed, the migration is not merged).
- `schema_version.version` becomes `bigint`: the loader widens it in its locked transaction before it applies anything
  (`ALTER TABLE ... ALTER COLUMN version TYPE bigint` only when it is still `integer`; hub: by the owner role, which
  owns the table). The `CHECK (version >= 1)` and the name check of the hub stay valid.

### 4. Order check: existing databases end up with the same schema as a fresh one

The risk of section "Options": production applied the migrations of the last release, then applies the pending ones in
ID order - a fresh database applies all in ID order. Both orders are known, so they are compared:

- `released.txt` per series lists each ID with the release it shipped in (`20261203101530 48`). The release script
  appends the IDs of a release when the release is cut; it is the only writer, so the file does not collide.
- Test `tests/platform/migrations/test_order.py`, for each series and each release since the cutover: database A =
  the migrations of releases up to it in ID order, then the rest in ID order; database B = all in ID order. The test
  compares a normalized catalog snapshot: tables, columns (name, type, default, nullability; not the position),
  constraints (`pg_get_constraintdef`), indexes (`pg_get_indexdef`), functions, triggers, grants, and the rows of the
  tables a migration seeds. A difference or a migration that fails to apply in either order fails the test with the
  IDs involved. Before the cutover all databases used number order, so older releases need no check.
- Because column positions can differ (two late `ADD COLUMN` on one table), code never depends on a column position:
  no `SELECT *` into a tuple, no `INSERT` without a column list. A check of this rule is part of the test.
- What a schema comparison cannot see - two migrations that change the same data and give different results in
  another order - is the residual risk of every non-serializing model. It is covered by `-- requires:`, by the review
  (a migration that updates existing rows names the migrations it relies on) and by the dry run on real data
  (section 5).

### 5. Dry run against a copy of production

As in the release dry run: restore the latest hub export into an empty database of the production release, run the
new `agent-hub migrate`, then run the hub tests' schema snapshot against a fresh database of the new release; both must
be equal. For the runner the same with the store of one platform device (copy by `pg_dump`). The first dry run is
part of the cutover PR (section 8) and repeated in each release dry run.

### 6. Check before the merge (ADR-386 §2, changed findings)

`agent/migrations` (status of the CI controller and field `migrations` on the "Pull requests" page) keeps its place
and its declaration `.agent/migrations.json` (new keys `"scheme": "id"` and `"baseline": <n>` per series). Its
findings become:

- `changed`: a migration of the base is modified, removed or renamed (unchanged rule);
- `name`: a new file that is neither `<id>_<name>.sql` nor a number up to the baseline, or a new numbered file above
  the baseline (with the hint to run `scripts/new-migration --convert`);
- `duplicate`: an ID that the base or the pull request already has;
- `requires`: a required stem that is neither on the base nor in the pull request, or has a larger ID.

`taken`, `gap` and the overlaps with other pull requests disappear: they cannot happen. A late migration is no
finding; the status names it as information ("applies after 20261203120000 on existing databases"). The order test of
section 4 runs with the test suite (on the merge result once ADR-386 §5 is built).

The branch keeper's renumbering (ADR-386 §3) is removed after the transition; during it, it converts the branch's
new numbered migrations above the baseline to IDs with the same rename and reference machinery (bytes unchanged).
The harness rules "Migrations and references in parallel branches" are rewritten: create a migration only with
`scripts/new-migration`, never edit, rename or remove a migration of the base, name requirements with `--requires`.

### 7. Transition and open pull requests

- The baseline is the highest number of each series on develop when the cutover PR merges; the loader and the
  declaration carry it as a constant. On 2026-12-03 that is hub 0070 (`0070_task_consumption`) and runner 0062 once the
  pending renumbering of the three runner 0058 files has merged. If another numbered migration merges before the
  cutover, the cutover PR raises the baseline to it. Proposal: from the acceptance of this ADR, only that runner
  renumbering merges a numbered migration; the others wait for the cutover (hours, not days) and are converted.
- Open pull requests with numbered migrations (the 17 above, among them #470, #454; #482 and #478 carry none on their
  current heads): after the cutover their new numbered files are refused (`name`) with the conversion hint. The branch
  keeper converts them on the next base move; a session can run `scripts/new-migration --convert` itself. Several
  migrations of one branch keep their order (consecutive IDs). References to the old number in the branch's own lines
  are rewritten by the keeper as today. A converted file keeps its bytes, also a header comment that names its old
  number.
- Nothing changes for the baseline files, their checksums or any reference to them.

### 8. Rollout and the way back

- **Release A** (cutover): the new loaders, the widening to `bigint`, the tool, the tests, the changed check, docs.
  It contains no ID migration yet. The way back to the previous release is a plain redeploy: the old loaders read a
  `bigint` version like an `integer`, and the rows are unchanged.
- **Release B** and later: the first ID migrations. Back from B to A is a plain redeploy as well (A knows IDs). Back to
  a release before A is refused by the old loaders (an applied version they do not know) - the same forward-only rule
  as for every migration today; the way back is then the restore of the last export into a database of that release
  (export header unchanged, runbook `export-restore.md`).
- Merging ID migrations to develop is allowed once A is merged; they reach production with B. A runner device that
  skips releases applies all pending IDs at once; the order test covers every release since the cutover.
- If the order test or the dry run finds a divergence that cannot be fixed with `--restamp` or `--requires`, the
  fallback inside this model is to serialize just that pair: the later migration requires the earlier one.

### 9. What changes where

- `src/agent_hub/db/migrate.py`, `src/agent_runner/store/migrate.py`, shared file loader; tests of both
  (`tests/platform/hub/db/test_migrate.py`, `tests/platform/runner/test_store.py`: gap tests become ID tests; the
  count tests via `len(load_migrations())` stay valid).
- `scripts/new-migration`, `released.txt` per series, `tests/platform/migrations/test_order.py`.
- `agent_runner.github.migration_numbers` (findings of section 6), `agent_runner.ci.migrations`,
  `agent_runner.github.keeper_migrations` (conversion only), `contracts/requests/objects.json` `migration_check`
  (additive: finding kinds `duplicate`, `requires`, field `late`), `web/src/core/pulls/view.ts`.
- Release scripts: the counting check "migrations in the image" compares counts; it becomes a comparison of ID sets:
  `agent-hub migrate --plan` (read-only, owner role) prints `plan <applied> <pending>`, and `--plan --list` the pending
  IDs one per line (IDs are not secrets); the release checks that the image's IDs = applied + pending and that no
  applied ID is missing in the image.
- Docs: `docs/platform/spec/02-data-model.md` §6, `docs/platform/agents.md` and its copies, `CONTRIBUTING.md`,
  `images/harness/RULES.md`, runbooks `hub-operation.md` and `local-development-and-tests.md`; ADR-386 gets "Superseded
  in sections 1, 3, 4 by ADR-504".

Built in this order, one pull request each: (1) loaders, `bigint`, tests; (2) tool, `released.txt`, order test;
(3) check, keeper conversion, contract, web, harness rules; (4) docs and CONTRIBUTING.md. (1) to (3) together form
release A.

## Consequences

- No branch ever renames a migration because another branch merged first; reviewed heads stay valid.
- A migration's name is fixed when it is created; references never change.
- Existing databases may apply a migration after newer ones. This is checked per release by the order test and the
  dry run, and a real dependency is declared with `-- requires:`.
- The baseline, the checksums, `schema_version` (apart from the column type), backups and goldens stay as they are.
- "Which migrations does this database have?" is answered by the set of IDs in `schema_version`, not by one number;
  operators and the release scripts use `agent-hub migrate --plan`.
