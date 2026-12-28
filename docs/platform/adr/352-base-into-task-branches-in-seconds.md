# ADR-352: Bringing the base into task branches in seconds, and keeping them current

Status: Accepted (2026-12-01); amended by [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md) (2026-12-05,
[E-72](../KONZEPT.md#e-72)): the keeper acts with the identity of the task's operations while the task owner still
writes in the workgroup (`credentials.acting.writing_owner`, skip `owner_gone`), not for the person of the last turn;
amended before that by [ADR-628](628-github-identity-of-the-task-owner.md) (2026-12-04): the keeper acts with the identity of the task owner;
amended by [ADR-386](386-migration-numbers-of-parallel-pull-requests.md) section 3
(2026-12-02): the keeper's merge commit may renumber the branch's own new migrations and update the references to them
in the branch's own lines; amended by [ADR-497](497-a-moved-target-branch-is-never-a-reason-to-wait.md) (2026-12-02):
the keeper no longer merges a clean base nor tells a session about it - only a conflict or a migration number the base
took gives a merge or a notice - and §5 runs the tests a new head needs at once, never "once the base stands still".
in the branch's own lines; amended by [ADR-491](491-guest-contract-changes-without-conflicts.md) (2026-12-02): section
4 "Guest version" is replaced, each guest contract change is one file and the guest version is derived from them;
amended by [ADR-681](681-github-app-company-identity.md) (2026-12-05): a GitHub App company record's merge commit is
signed by GitHub, and a merge its installation may not write for `workflows` ends `behind` (amendment "Signed");
amended by [ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md) (2026-12-04): the hub assigns
every linked pull request of an open task to the device of the task's newest main session, whatever opened it, and
a conflict is told to that session in any state - held for the next step of a turn, relayed through the hub for a
session that failed or stopped - once per conflict state instead of once per base tip (amendment "2026-12-04,
ADR-608").
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): the branch keeper's GitHub reads, merge commit and signature run in the central executor, never in the runner of a platform device; the workspace export and import are sealed between the guest and the central executor, and the runner keeps only the timing of the round (§2, §4, P4);
devices of an organization keep this decision until D-538-1 (§6).
Amended 2026-12-15 by rule E-88 ([ADR-1316](1316-hub-work-runs-only-on-the-hub.md) P9; ADR-538 §4b point 7, pull request #1320): the keeper's round, its timing and its reads run on the hub, not on the runner or the central executor; who writes the merge commit is ADR-1316 D-4.
Superseded in part by [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (work package P9a, #1965, decision D-4): the branch keeper is gone - no platform component writes a commit on a task branch any more, neither the keeper's merge of a moved base nor its renumbering merge;
the conflict watch of ADR-608 (`agent_runner.github.watch`, hub side `agent_hub.contexts.watch`) tells the sessions of a conflict and the hub's auto-fix of ADR-1088 orders its fix, the session makes every commit itself; the migration note is now the refusal text of `github.merge` (`github.migration_note`), and the transfer kinds `keeper_export` and `keeper_import` are refused (`header_invalid`).
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): where this decision names the workgroup's repository list, read the repositories assigned to the workgroup, which the hub checks.

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-25](../KONZEPT.md#e-25)
- Deviates from DESIGN.md: no
- Summary: Merging develop into a task branch took hours on 2026-12-01 (#320).
  Four causes are removed: the commit limits counted test artefacts of the workspace and the base's cleanly merged files, `github.merge_base` downloaded and rewrote the whole repository twice per call and every whole-repository operation of the runner slowed every other one down, the platform never noticed a moved base by itself, and derived files conflicted in every merge.
  The runner now leaves untracked build artefacts out of every commit, counts in a merge commit only the session's own changes on top of the prepared merge, takes the head's contents of a merge from the workspace export it already made and reads only what the base changed, bounds the merge to 10 minutes with phase lines in the log and lets at most three whole-repository walks run at once;
  a branch keeper merges a moved base into the open pull requests of idle tasks itself or tells the task at once which files conflict; the guest's contract digest stands next to its version, the audit actions of the contract test are collected, and the merge lane runs the tests a merge touches before the full suite

Implements HOT-43 ("mir ist überhaupt nicht klar warum das so lange dauert, scheint mir ein bug zu sein") and
[E-19](../KONZEPT.md#e-19) (exclude the class, not the case), with [E-25](../KONZEPT.md#e-25) (no new protective
checks: what is left out of a commit is what `git` never adds either).
Builds on ADR-084 (fixing conflicts by a merge
commit), ADR-015 (commits through the Git Data API) and ADR-070 with its addendum HOT-28 (continuations of the
platform).

## Context

Findings of 2026-12-01 for #320 (task branch `ad5f2026-orchestrator-hosted`):

- 09:01 and 09:02 UTC: the merge commit with develop was refused twice with `size_exceeded` ("The commit changes more
  than 500 files").
  Develop brought 354 files since the merge base, 13 of them changed on both sides; the merge commit
  counts only new content (ADR-084 §4), so the real changes stayed far below 500.
  The rest were files the workspace held
  and no tree did: the session ran the tests in its work VM and brought files back (`workvm_sync from_vm`), compiled
  Python files among them.
  The runner exports the workspace without `git` and committed every file it found as new.
  Commit `985081a9` of the same task at 11:44 carried 29 `__pycache__` files that way (`.gitignore` lists
  `__pycache__/` and `*.py[cod]`).
  The 13 files both sides changed also counted: a clean line merge gives a blob
  neither side has.
- `github.merge_base` took 1:42 at 08:49 alone, 2:16 at 09:17 with two at once and 8 to 31 minutes between 11:23 and
  12:23 with about ten at once; the two of 12:39 and 12:45 never ended, and commits took about 20 minutes from 12:10 on
  (18 s at 08:55).
  Every call exported the workspace (11 268 files), downloaded and rewrote the head's and the base's
  tarballs (the whole repository twice) and imported the whole result - all in the runner's one process, so each walk
  slowed down every other one.
- After the push at 11:59 five pull requests landed on develop; #320 conflicted again and nobody knew until a person
  looked.
  The person then merged by hand with local `git` in a few minutes; the five conflicts were mechanical:
  `contracts/VERSION`, the ADR index and tests naming the guest version.
- Of 69 merge commits in the repository from 2026-11-20 to 2026-12-01, conflicts fell on `contracts/VERSION` (28,
  computed since #333), the ADR index (11, one file per ADR since #336), the digest table of
  `tests/platform/guest/test_contract_version.py` (8), `tests/platform/contracts/test_enums.py` (8),
  `tests/platform/guest/test_server.py` and `test_control.py` (5 each, they name `agent_guest.__version__` now) and
  `src/agent_guest/__init__.py` (3).
- After every merge of develop the full suite ran (about 20 minutes), long enough for develop to move again.

## Decision

### 1. What the commit limits count

- **Build artefacts** (`github.artefacts`): a new path with a segment `__pycache__`, `.pytest_cache`, `.mypy_cache`,
  `.ruff_cache`, `.tox`, `.nox`, `.venv` or `node_modules`, a file `*.pyc`, `*.pyo`, `.coverage`, `.coverage.*` or
  `.DS_Store` is never added by `github.commit` (`commit.new_tree`).
  An artefact the parent tracks stays a normal file.
  The workspace digest of `merge_prep` leaves them out too, so they make no workspace dirty for `github.merge_base`.
- **Merge commit** (`merge_commit.plan`): the new content (`upload`, as before scanned and uploaded) and the counted
  paths (`counted`) are apart: only a path whose blob is not the merge result the preparation stored counts for the
  500 files, 10 MiB and 50 MiB - the session's own changes on top of the merge, resolved conflicts included.
  What the
  base brings, also as a clean line merge, never counts.

### 2. `github.merge_base` in seconds

- The pre-check's export of the workspace stays in the operation's scratch directory; the executor takes the head's
  contents from there.
  Only while more than 1 000 contents are missing (an empty or discarded workspace) it reads the
  head's tarball, and the base's only if still more are missing; the rest - usually just what the base changed - comes
  with `GET /git/blobs`, eight at once.
  For #320 that is one export, a few hundred small reads and one import instead
  of an export, two tarballs of the whole repository and an import.
- `git` on the runner was considered and not taken: the runner keeps working without the `git` binary and without
  running anything of a repository (ADR-084, ADR-015), and the time went into reading the whole repository again, not
  into the merge itself.
- **Time limit**: the executor ends after `LIMIT_S` (600 s) with `timeout` and a message to call it again; nothing
  hangs.
- **Progress**: one log line per phase (`runner.github merge_base_phase ... phase=started|trees|contents|merged|
  imported|timed_out elapsed_ms=...` with counts and the source of the contents) and the phases with their times in
  the final line.
- **Slots** (`github.heavy`): at most three whole-repository walks run at once per runner - `github.checkout`, the
  exports of the `github.commit` and `github.merge_base` pre-checks, the `github.merge_base` executor and the keeper's
  export and import; the others wait in the order they came (logged with the time waited).
  Each then runs at the
  speed of one.

### 3. The platform keeps task branches current (`github.keeper`)

- Every 120 s the runner looks at the open pull requests its tasks opened (`github.create_pull_request`, not from a
  fork) whose task still has a live main session.
  A base tip seen before costs one ref read.
- It acts only while that session is `idle` or `suspended`, never during a turn, with the identity the task's
  operations would use (ADR-078 resolution; since ADR-636 the task owner's, the person of the last turn plays no part),
  within the workgroup's repository list and never on a protected branch.
  That person counts only
  while the device's verified log still gives them `wg:write` on the session's workgroup
  (`credentials.acting.still_acting`; since ADR-636 the task owner, `writing_owner`); otherwise the round does nothing
  (`owner_gone`; `no_owner` while the owner is not known) and no personal connection is used.
- The merge is computed as `github.merge_base` computes it, from the three trees and the contents of the files both
  sides changed only.
  - **Conflicts**: the task is told at once, with the list of conflicting files (up to 50 named).
  - **Clean, and the workspace is exactly the branch head** (the session is idle, no merge prepared or unpushed, a fresh
    export equals the head): the keeper commits the merge itself through the Git Data API (parents head and base tip,
    GitHub's tree checked against the computed one), moves the branch by fast-forward only, imports the merged files
    into the workspace and remembers it as clean at the merge commit.
    The task is told what was merged.
  - **Clean, but the workspace holds work that is not on the branch** (or the session is suspended): nothing is merged
    over it; the task is told to merge once its work is pushed.
- The notice is a platform prompt with its own sender line (`speaker.PLATFORM_BRANCH`: the platform, not a person, a
  notice and no new instruction; with the imitation sentence of ADR-083 when its text holds a look-alike of a sender
  line), stored with the person of the last turn (cause `branch`, runner migration `0048_branch_keeper`) like the
  continuations - with nobody when that person no longer writes in the workgroup; a suspended session is resumed for
  it.
  The branch names, paths and file names it quotes stand on one line, escaped as ADR-083 section 1 says.
- Every base tip is one action and one notice per session and pull request (`runner.branch_keeper`).
- The keeper's merge commit is not signed: it carries the base's commits and no change of the task (beyond the
  renumbering of the branch's own migrations of ADR-386 section 3).

### 4. Derived files without conflicts

- `contracts/VERSION` (computed since #333) and the ADR index (one file per ADR since #336) stay as they are.
- **Guest version**: the digest of the guest's contracts stands in `src/agent_guest/__init__.py` next to
  `__version__` (`CONTRACTS_DIGEST`); the table of the test is gone.
  Two pull requests that change guest contracts
  conflict in these two lines only, and the resolution is mechanical: the base's lines, then
  `python scripts/guest_version.py --bump`.
- **Audit actions of the contract test**: `test_enums.py` collects every `<change>_AUDIT` constant itself; a change adds
  its constant and no longer extends one shared expression.

### 5. The merge lane

After a merge of the base into a branch the lane runs `make platform-test-affected` (`scripts/affected_tests.py`: the
tests of every package the merge changed and every test that uses a changed module directly or through other modules,
read from the imports, plus the top-level tests; anything it cannot place selects all of `tests/platform`; since #621
the same selection as the CI of a pull request, 07-testing.md section 8, so it is wider than the areas it named before);
the full `make platform-ci` runs once, on the finished change, before the merge into the base.
A
moved base is never a reason to defer it: "finished" is the state of the task's own change (ADR-497).

## Consequences

- A merge commit of a large base into a long-running branch is refused only for the branch's own changes.
- A merge base of #320's size reads a few hundred contents instead of the repository twice, and under load the walks
  wait for each other instead of slowing each other down; a stuck merge ends after 10 minutes.
- An idle task's branch follows its base by itself; a task learns of a conflict within one round (two minutes), not when
  somebody looks.
- A session that changes guest contracts runs `scripts/guest_version.py --bump` instead of editing a table.
- Not covered: a conflict in content both sides changed still needs the session; the keeper does not act on a pull
  request of a fork, on a task without a live main session or while a turn runs.

## Amendment (2026-12-01, review of HOT-43)

The owner's rule: Warten auf Platz ist immer ein Fehler.
Instructions to sessions arrived late or not at all on the
evening of 2026-12-01.
Changed against the decision above:

- **No slots** (§2 "Slots" is withdrawn): nothing uses `github.heavy` any more - also not `github.bundle` (HOT-58),
  which took a slot meanwhile; the module is left as an empty docstring until it can be deleted (a commit operation
  cannot remove a file the base still holds).
  No whole-repository walk waits for a place; the walks run in the `bulkio`
  pool, which grows with the load instead of holding eight threads.
- **Time limit** (§2): the 10 minutes end before the workspace import; a started import is never cut off, so the
  preparation and the digest always follow it.
- **The keeper gives way to instructions** (§3): GitHub reads, the export and the merge run without the session's lock;
  the lock is taken only for the switch (ref update, import, notice), never while a delivery waits for it, and the
  keeper stops at every safe point when a prompt arrived.
  The candidates of one tick run side by side, and a failure
  ends only its own candidate's round.
  The daemon's loop (`github/tasks.py`) starts the next tick only after every
  candidate's round of the current one ended, so ticks never overlap and a slow candidate delays the next tick for all
  candidates; the guard that leaves a candidate alone while its round still runs (`keeper.running`) only takes effect
  when `keeper.run_once` is called again before an earlier call ended.
  The resume of a suspended session for a notice
  runs without the lock. §3's "Every 120 s" and the "two minutes" of the Consequences count from the end of the
  previous tick.
- **Crash between ref update and import** (§3): the row is `merging` with the merge commit before the ref moves
  (runner migration `0057_keeper_merging`).
  A failed ref update is checked against the branch at once: a branch that
  holds the merge goes on as moved (import, `merged` or `stale`), one that does not drops the row, and when GitHub
  cannot say the row stays.
  The next round finishes a row left behind as `stale` (the notice asks for a checkout) when
  the branch holds the merge commit - its head or an ancestor, also with commits on top - or drops it.
- **Late notices** (§3): a notice that could not be handed over is handed over by a later round, except a conflict or
  behind notice of an older base tip or one the branch caught up with by itself, which is dropped; untold merges of
  the keeper on older tips come with the next notice.
- **Signed** (§3, "The keeper's merge commit is not signed" is withdrawn): the merge commit carries the resolved
  identity as author and committer and its SSH signature over exactly the commit object GitHub stores; an identity
  without a signing key gets `behind` and the keeper does not merge.

  > **Amended by [ADR-681](681-github-app-company-identity.md) (2026-12-05):** for a company record that holds a
  > GitHub App the keeper's merge commit carries no author, committer or signature: GitHub signs it as `<slug>[bot]`,
  > and the acting person is its `Co-authored-by` trailer.
  > Such a record merges without a signing key.
  > A merge that
  > brings a change below `.github/workflows/` the App's installation lacks `workflows` for writes nothing and ends
  > `behind` with the path `.github/workflows/`; its notice gives that reason (`NO_WORKFLOWS`).
- **Tracked artefacts** (§1): the workspace digest leaves out only artefacts the compared tree does not track; the
  remembered state keeps the tracked ones (`workspace_state.artefacts`).

## Amendment (2026-12-02, ADR-497)

The owner's rule: a moved target branch is never a reason to wait.
Every merge of a clean base was a new head that
voided the tests, the local CI report and the reviews a session had finished, and with `develop` moving every few
minutes sessions merged, waited and started over without end.
Changed against the decision above:

- **The keeper no longer keeps branches current** (Summary, §3 "Clean, and the workspace is exactly the branch head"
  and "Clean, but the workspace holds work ...", Consequences "An idle task's branch follows its base by itself" are
  withdrawn): a clean base without a finding of the branch's migration numbers gives no merge, no row and no notice,
  and the workspace is not exported for it.
  The keeper merges a clean base only when it took migration numbers of the
  branch that the keeper renumbers (ADR-386 section 3); other findings of the branch's migrations get the notice
  `findings` without a merge (ADR-497 step 4b).
  It tells a conflict at once - also one of the branch's own later
  commits with a base tip it left alone.
- **Every notice says exactly what to do** and what the new head needs, and that the session never waits for the
  base to stop moving; the sender line names a conflict or a renumbering, not a movement.
- **§5**: the tests a new head needs run at once; the full suite runs on the finished change.
## Amendment (2026-12-02, ADR-491)

§4 "Guest version" and the consequence "A session that changes guest contracts runs `scripts/guest_version.py
--bump`" are replaced by [ADR-491](491-guest-contract-changes-without-conflicts.md): the two lines still conflicted
between every two pull requests that changed guest contracts, because each picked its version before it was merged.
`CONTRACTS_DIGEST` and `--bump` are gone; each change is one file `src/agent_guest/contract_changes/<NAME>.json`
(`scripts/guest_version.py --record`), the version is derived from these files, the check compares a pull request with
its base, and a later gate names the change.

## Amendment (2026-12-04, ADR-608)

§3, first bullet: the keeper no longer looks only at the open pull requests its tasks opened.
Its candidates are also
every linked pull request of an open task the hub assigns to the device of the task's newest main session, whatever
opened it (`github.watch.extra`), and a conflict of one is told to that session in any state: held for the next step
of a turn, handed over by the watch for a working session the keeper never tells, relayed through the hub for a
session that failed or stopped ([ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md)).

§3, bullet "Every base tip is one action and one notice per session and pull request": a conflict is told once per
conflict state, not once per base tip.
A later head whose conflicting files differ on the same tip renews the row of
that tip (new head, files and time, so a new notice ID) and is told again; the same named files on a new head are the
same conflict and are not told again - unless the pull request was read `clean` in between: a fixed conflict that
comes back is a new one, also in files the session was told before; a conflict without a file list (one too large to compute, or a fork's row from
before c92f3ca0 - since then a fork's conflict has its files like any other) is new on every new head (ADR-608
section 2).
