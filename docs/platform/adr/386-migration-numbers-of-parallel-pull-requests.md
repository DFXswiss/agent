# ADR-386: Migration numbers of parallel pull requests - checked before the merge, renumbered by the branch

Status: Accepted (2026-12-02; the owner took section 1: the gapless numbers stay, a collision is checked before the
merge and the branch that is not merged yet takes the free number by itself).
Section 2 built with #386, section 3 in
the branch keeper, section 4 in the harness rules; section 5 rests with the CI task (#285).
Superseded for ID series
by [ADR-504](504-migration-ids-instead-of-numbers.md): in a series that `.agent/migration-ids.json` names, sections 1
to 4 hold with IDs instead of numbers as ADR-504 §6 says (no `taken`, no `gap`; the keeper converts and restamps);
numbered series keep this ADR, amended by ADR-504 §7 for the repair of a duplicate.
Amended by
[ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md) (2026-12-07): `pr show` passes `migrations` on
only when it reads the pull request through a device (`--fresh`, a kept conflict, no current state; amendment
"2026-12-07, ADR-608").
Amended by [ADR-855](855-the-merge-checks-migration-numbers-itself.md) (2026-12-09): §1 - `github.merge` itself
refuses a collision at the merge, against the current tip of the base, also while no CI runs (amendment "2026-12-09,
ADR-855").
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): §3 - the keeper's renumbering merge commit is computed, signed and pushed by the central executor, with the workspace export and import sealed between the guest and the central executor (§2, §4, P4); devices of an organization keep this decision until D-538-1 (§6).
Superseded in part by [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (work package P9a, #1965, decision D-4): §3 - the branch keeper is gone and no platform commit renumbers a task branch any more;
the session renames its migrations itself and learns of a collision only from the status `agent/migrations` and the refusal of `github.merge` (`github.migration_note.merge_refusal`), which now carries the keeper's note;
the keeper's notice to an idle or suspended session has no counterpart yet (open, status of P9a in ADR-1316);
the transfer kinds `keeper_export` and `keeper_import` are refused (`header_invalid`).

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19)
- Deviates from DESIGN.md: no
- Summary: On 2026-12-01 two pull requests merged three minutes apart each brought runner migration 0049; develop then had the number twice and no runner of it started (`migration_invalid`).
  GitHub showed both as free of conflicts because the files are named differently, and no test runs at the merge.
  The gapless numbering stays - checksums, `schema_version`, the restore of backups and the separate runner and hub series rely on it.
  Instead every open pull request now carries the commit status `agent/migrations` and its state on the platform's "Pull requests" page says "Not mergeable" when its migration number is taken on the base, leaves a gap, is used twice or when it changes a migration the base has - with the number to take - and names other open pull requests that take the same number.
  Decided on 2026-12-02 and built: the branch keeper renames a branch's own new migration to the free number when it brings the base in (or names the free number when it cannot merge), the harness tells agents how to name migrations and to leave references to merged migrations and ADRs alone,
  and agent/migrations becomes a required check of develop with "up to date before merging" (a setting of the owner); the CI checks on the merge result rest with the CI task;
  withdrawn on 2026-12-21 by the owner's order (ADR-1921 correction): no ruleset of `develop` requires `agent/migrations`.
  Since the amendment of 2026-12-27 of ADR-1921 the ruleset of `develop` requires the light checks, and `agent/migrations` stays unrequired.

Implements HOT-54.
Builds on ADR-027 §5 (a later migration takes the next free number; duplicates are refused at the
merge and the rebasing branch renumbers its own unreleased file - the refusal was never built after the merge script
gave way to pull requests), ADR-352 (the branch keeper of HOT-43), ADR-370 (GitHub's quota: conditional requests) and
spec 16 §18 (the CI controller and its GitHub App "agent CI", #285).

## Context

- 2026-12-01, 22:04 CET: #320 merged with runner migration `0049_orchestrator_state.sql`; 22:07 CET: #370 merged with
  runner migration `0049_operation_quota.sql`.
  `agent_runner.store.migrate.load_migrations` (and
  `agent_hub.db.migrate.load_migrations` for the hub) require the versions 1..n and raise `migration_invalid`: a runner
  of develop did not start.
  Fixed by #380.
- GitHub showed both pull requests as mergeable: two different file names never conflict.
  The test that would have
  found it (`tests/platform/runner/test_store.py`, gapless versions) runs in a branch, not at the merge.
- At the same time seven open pull requests had migrations whose numbers were taken or doubled: #273 (hub 0052, runner
  0049), #285 (runner 0050), #325, #344, #371 (hub 0052), #379 (hub 0053, runner 0049).
  The numbers were given by hand
  in merge order; while renumbering by hand, references to other migrations and to ADRs slipped (#320, #324, #325) and
  had to be corrected again.
- Cause: every task takes the next free number of its branch.
  With many tasks in parallel a collision is the normal
  case, and nothing compares a pull request with its base at the merge.

What relies on the gapless series today:

- **Checksums.**
  Each database stores `(version, name, checksum)` of every applied file; the runner refuses a version it
  does not know (`migration_unknown`) or whose bytes differ (`migration_checksum_mismatch`), the hub compares the
  applied rows with the first k files (`pending`).
- **`schema_version`.**
  `version integer PRIMARY KEY` in `runner.schema_version` and `hub.schema_version`; "applied"
  means a prefix 1..k.
- **Restore.**
  A hub export carries the checksums of `hub.schema_version` in version order (`backup/export.py`);
  `restore` accepts it only into a database with exactly that list (`backup/restore.py` `_check_schema`).
- **Two series.**
  Runner and hub are numbered apart and deployed apart (hub image, every runner device).
- **Goldens.**
  The golden images do not contain the stores; their cache key covers `images/`, `src/agent_guest/`,
  `contracts/` and `src/agent_runner/vm/` (ADR-027 §7).
  Migrations do not touch them.
- **References.**
  Specifications, ADRs and code comments name migrations by number ("runner migration 0048",
  `0048_branch_keeper`).

## Decision

### 1. The numbering stays; collisions are refused at the merge and resolved by the branch (decided 2026-12-02)

Amended by ADR-504 §7: a migration on develop that no release shipped (`released.txt` of the series) may be renamed
to repair a duplicate number on develop; only unreleased files move, the result is gapless, and a released file is
never renamed.

The series stay `NNNN_<name>.sql`, gapless from 0001, one per store.
Merge order decides the numbers: whoever is merged
first keeps the number, the other branch takes the next free one before it can be merged.
Nobody gives numbers by hand:

- the check of section 2 makes a colliding pull request red the moment the base takes its number;
- **required check**: `agent/migrations` becomes a required status check of `develop` with "Require branches to be up
  to date before merging" (a setting of the repository, made by the owner).
  Withdrawn on 2026-12-21 by the owner's order ([ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md), correction): `agent/migrations` stays unrequired there.
  Changed by its amendment of 2026-12-27: the ruleset of `develop` requires the light checks, still not `agent/migrations`.
  Without "up to date" a status computed
  before the other merge would still be green - exactly the three minutes between #320 and #370; with it GitHub accepts
  the merge only of a head that contains the current base, and that head is checked again;
- **renumbering by the branch** (section 3): when the branch keeper brings the base into a task branch and a new
  migration of the branch is `taken`, `duplicate` or `gap`, it renumbers the branch's new migrations of that series from
  the free number, in their order, in the same merge commit; other findings (`changed`, `name`) are only named.
  A
  renamed migration keeps its bytes, so its checksum stays; no lasting database has applied a migration that is not
  merged.
  References to the old names `NNNN_<name>` are rewritten only in lines the branch itself wrote, never in a line
  of the base.

Alternatives:

- **Names that never collide (time stamp, pull-request number or random ID) with an order the loader derives from the
  applied rows and the files.**
  No renaming ever, any merge order.
  But two databases then apply the same set in
  different orders: production in merge order, a fresh store, a test database and a restored backup in name order.
  The
  migrations of parallel branches were written without knowing each other, so this is correct only when they commute,
  which nothing can check in general - and a failure appears first on the long-lived stores (the hub, every runner
  device).
  It also changes everything listed above at once: `schema_version` gets a text key, migrated on the hub and on
  every device independently; the prefix rule of the hub, `migration_unknown` of the runner, the export header and the
  restore check become set rules (old exports keep the list); references change from numbers to names.
  A large change
  that cannot be taken back, on a fleet, for a problem that exists only before the merge.
  ADRs use pull-request numbers
  (ADR-027 amendment) because an ADR has no order; migrations have one.
- **Numbers given at the merge (a merge bot or merge queue).**
  Needs every merge to go through the platform; today the
  owner merges on GitHub.
  The rename lands after the review, so verdicts bound to the reviewed head (`review.verdict`)
  no longer apply, and the bot has to rewrite references at the last moment - where the hand renumbering slipped.
  It
  is section 3 at a worse moment.
- **Keep everything and only warn.**
  That was the situation on 2026-12-01; a warning does not stop a merge.

### 2. The check (built, #386)

Amended by ADR-504 §7: the check reports no `changed` for the byte-identical renames of unreleased files that repair
a duplicate number of the base, and judges the target numbers of such a repair against the base without the files it
moves.
Until a release cut after the seed is listed in `released.txt`, such a rename stays `changed` with the text
"repair of a duplicate: the review decides which files are unreleased".

- `.agent/migrations.json` of the base declares the series: `{"series": [{"name": "runner", "dir":
  "src/agent_runner/store/migrations"}, {"name": "hub", "dir": "src/agent_hub/db/migrations"}]}`.
  It is read from the
  base, so a pull request cannot switch off its own check; a repository without it is not checked.
- `agent_runner.github.migration_numbers.assess` compares the files a pull request changes (GitHub's
  `pulls/{n}/files`, merge base to head) with the file names of each directory on the base:
  - `changed`: a migration the base has is modified, removed or renamed (every store that applied it would refuse to
    start with `migration_checksum_mismatch`);
  - `name`: a new `*.sql` that is not `NNNN_<name>.sql`;
  - the new migrations of a series must take `free`, `free + 1`, ...
    (`free` one above the base's highest number);
    numbers already right stay, the others are `taken` (on the base), `duplicate` (twice in the pull request) or `gap`,
    each with the number it has to take.
    Any finding blocks.
    Other open pull requests on the same base whose new migrations take one of the same numbers are
    named as a hint (`overlaps`): only one can be merged first.
- **Status at the pull request**: the CI controller (`agent_runner.ci.migrations.MigrationGate`, spec 16 §18.1 step 8)
  posts `agent/migrations` on the head of every open pull request of a declaring base: `failure` "not mergeable:
  runner 0049 is taken on develop, use 0050", or `success` with the numbers and the overlapping pull requests, or
  "no migration" (so the context can be required).
  It reads names only and runs nothing, so it covers every open pull
  request, also one the controller refuses to check because no session of the platform created it.
  The base's
  directories are read again on every poll while a pull request on it touches a migration: a status turns red as soon
  as the base takes the number.
  A status is posted only when it changes.
- **"Pull requests" page**: `github.pull_status` adds `migrations` to an open pull request of a declaring base
  Superseded in part by ADR-1316 (2026-12-15, work package P2): the device request is removed; the page shows the commit status `agent/migrations` of the head from the hub's row of the pull request instead.
  (`contracts/requests/objects.json` `migration_check`): `blocked`, the findings with the number to take, the new
  migrations and the overlaps with the other pull requests of the same request.
  The web row shows "Not mergeable:
  migration numbers" with one line per finding, else the new numbers, and the overlaps; the agent tool's `pr show`
  passes the field on.
  A read that fails leaves the field out, never the pull request.
- **Quota**: every read is a `GET` through the client's response cache, asked again with `If-None-Match`; an unchanged
  declaration, directory or file list is a `304` that GitHub does not count (ADR-370).
  The CI app keeps one cache for
  all its calls; a pull request's files are read once per head.
- The field is optional in the contract; the web client and the agent tool accept answers with and without it, so
  devices and clients can be updated in any order.

### 3. The branch keeper renumbers or names the collision (built)

Superseded in part by ADR-1316 (work package P9a, #1965, decision D-4): the keeper of this section is gone and no platform commit renumbers a task branch; the session renames its migrations itself and learns of a collision only from the status `agent/migrations` and the refusal of `github.merge` (`github.migration_note.merge_refusal`), which carries the note below;
the keeper's notice to an idle or suspended session has no counterpart yet (open, status of P9a in ADR-1316);
the transfer kinds `keeper_export` and `keeper_import` are refused.

Amended by ADR-504 §7: the keeper renumbers nothing on a branch that repairs a duplicate of the base (it names a new
collision instead), its notice never says "undo the change" for such a repair, and the notice's closing sentence on
such a branch says to move only unreleased migrations and to rewrite the references to them, also in lines on develop.

When the keeper (ADR-352 §3) acts on a moved base of a declaring repository, `github.keeper_migrations` checks the
branch's own changes (merge base to head) against the new base tip with the function of section 2:

- **The keeper merges itself** (clean, the workspace is the branch head): in a series where a new migration of the
  branch is `taken`, `duplicate` or `gap`, every new migration of the branch in that series is renumbered from the
  base's free number in its own order (version, then name), so a migration that builds on another one still runs after
  it; a number already right stays.
  All renames happen at once in the merge commit, and a renamed migration keeps its
  bytes (also a header comment naming its old number), so its checksum stays.
  The old names (`0049_operation_quota`)
  are replaced by the new ones as whole words in the branch's own regular text files - every path whose merged entry
  differs from the base's except every `.sql` file of a series directory (a new migration that is not renamed keeps its
  bytes too), at most 2 MiB, no NUL byte - and in a file the base has too, only in lines the base's version does not
  have, compared without their line ending (a file whose base version is not at hand is left alone).
  A line of the base
  is never changed.
  A file left alone that still names an old name is named in the notice, for the session to check.
  Nothing is renamed while an old or new name also names another migration in any series (hub `0002_quota` next to
  runner `0002_quota`), or two renames share an old or a new name (hub and runner both moving `0002_quota`): a
  reference could not be told apart, so the notice names the numbers instead, in the branch's order.
  The merge commit
  message and the notice list the renames and the files whose references changed; the workspace gets the renamed files
  with the merge.
  When the base's versions of the changed files are too many to read, the merge goes on with the
  renames and those files keep their text (and are named).
  This deviates from ADR-352 §3 ("carries the base's commits
  and no change of the task") only by these renames and reference updates, as section 1 decided.
- **Otherwise** (conflicts, work in the workspace that is not on the branch, a suspended session): nothing is renamed;
  the notice names each collision and the number to take ("db 0002_mine.sql: 0002 is taken on main; rename it to
  0003_mine.sql"), with the rule to change only the branch's own files.
  A notice handed over in a later round names
  them again from the trees, or for a merge the keeper made the note from its merge commit message (which carries the
  note whenever there is one), also once that merge made the branch up to date with the tip, or with the next notice
  when the base moved again first.
  While a credit or model
  pause holds the session the keeper neither merges nor reads a note: the notice could not be handed over.
- A change of a migration that is on the base, or a name that is not `NNNN_<name>.sql`, is only named: they need the
  session.

No runner migration: the note is computed when the keeper acts and, for a notice handed over later, again from the
three trees, or read back from the commit message of a merge the keeper made.

Amended by [ADR-497](497-a-moved-target-branch-is-never-a-reason-to-wait.md) step 4b (2026-12-03): the keeper merges
only when it renumbers.
When the findings hold no rename it makes - a held rename, a changed base migration, a name
that is not `NNNN_<name>.sql` - there is no merge; the row and notice `findings` (runner migration
`0061_keeper_findings`) tell the session the change to make, once per set of findings (stored with the row, so also
once over a restart of the daemon), and a notice whose findings the branch fixed by itself is dropped.

### 4. Harness rules (`images/harness/RULES.md`, "Migrations and references in parallel branches"; HOT-54 3/3)

Amended by ADR-504 §7: "never edit, rename or remove a migration that is on the base branch", "restore its exact name
and bytes" and "never change a reference to a migration ... that is on the base branch" each have the exception of the
repair of a duplicate on develop that the platform names: only unreleased files move, and the references to them are
rewritten.

The harness tells every session:

- a migration is `NNNN_<name>.sql` with the next free number of its series on the current base; refer to it by its
  full stem (`0050_operation_quota`) so a rename is mechanical, and take a new number only when the platform says so;
- a migration on develop is never edited, renamed or removed; a change is a new migration;
- references to migrations and ADRs that are on develop are never changed while renumbering - only the branch's own
  new files are renamed and only references to them are updated.

### 5. Tests at the merge (with the CI task, #285)

The real gap is that no test runs at the merge.
The CI controller runs `.agent/ci.json` on the head of a pull request;
proposed for the CI task: run the checks on GitHub's merge result (`refs/pull/<n>/merge`, or the head after the keeper
brought the base in) and make them required together with "up to date before merging".
Withdrawn on 2026-12-21 for `develop` by the owner's order (ADR-1921 correction).
Changed by the amendment of 2026-12-27 of ADR-1921: the ruleset of `develop` requires the light checks of the head, not of the merge result, and no head up to date with its base.
`tests/platform/runner/
test_store.py` and the hub's migration test would then have refused #370.
The migration check of section 2 stays the
fast answer: it needs no VM and is red within one poll.

## Consequences

- A pull request whose migration number is taken, doubled or leaves a gap, or that edits a merged migration, is shown
  as not mergeable on GitHub and on the "Pull requests" page, with the number to take.
- It blocks the merge on GitHub only once `agent/migrations` is a required check of develop (section 1, a setting of
  the owner).
  No ruleset of `develop` requires `agent/migrations` (the owner's order of 2026-12-21, unchanged by the amendment of 2026-12-27 of ADR-1921, which requires the light checks), so it never blocks the merge on GitHub; `github.merge` and the hub's merges still refuse a finding (amendment of ADR-855 below).
  Until the CI controller runs for the repository the GitHub status is missing; the page works with any
  device.
- Nothing changes for the loaders, `schema_version`, backups or goldens.
- Two open pull requests with the same number are both green until one is merged; each names the other.

## Amendment (2026-12-07, ADR-608)

Section 2, bullet "Pull requests" page, "the agent tool's `pr show` passes the field on": since
[ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md) `pr show` shows the state the platform keeps
while the hub calls it current and then reads no pull request through a device (except a kept `conflict`), so it
carries no `pull` and no `migrations`; since PR-LIST-OPEN (2026-12-12, contracts/changes/PR-LIST-OPEN.md) `pr list`
reads no pull request through a device without `--fresh`, also for a state that is not current; with `--fresh` both
carry them.
`pr show` passes `migrations` on when it reads the pull request through a device: with `--fresh`, for a
kept `conflict`, and for a link without a current state.
The web shows the kept state at once and reads through a
device, in the background, only a link whose kept state is not current, one without one and a kept conflict
(PR-LIST-OPEN); it shows the field once such a read answered.

## Amendment (2026-12-09, ADR-855)

Section 1, "collisions are refused at the merge": besides the required check, `github.merge` assesses the pull request
against the current tip of its base in its pre-check and again right before the merge call, one merge at a time per
repository and base, and refuses a finding with `merge_outdated` and the keeper's note - also while no CI runs.
A
merge on GitHub's page stays guarded only by the required check; whether `agent/migrations` becomes one is open
decision D-855-1 of [ADR-855](855-the-merge-checks-migration-numbers-itself.md).
D-855-1 is answered by the owner's order of 2026-12-21 (ADR-1921 correction): `agent/migrations` is no required check of `develop`, so a merge on GitHub's page is not held by it.
