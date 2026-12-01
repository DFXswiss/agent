# ADR-352: Bringing the base into task branches in seconds, and keeping them current

Status: Accepted (2026-12-01)

- KONZEPT: [E-19](../KONZEPT.md#e-19), [E-25](../KONZEPT.md#e-25)
- Deviates from DESIGN.md: no
- Summary: Merging develop into a task branch took hours on 2026-12-01 (#320). Four causes are removed: the commit limits counted test artefacts of the workspace and the base's cleanly merged files, `github.merge_base` downloaded and rewrote the whole repository twice per call and every whole-repository operation of the runner slowed every other one down, the platform never noticed a moved base by itself, and derived files conflicted in every merge. The runner now leaves untracked build artefacts out of every commit, counts in a merge commit only the session's own changes on top of the prepared merge, takes the head's contents of a merge from the workspace export it already made and reads only what the base changed, bounds the merge to 10 minutes with phase lines in the log and lets at most three whole-repository walks run at once; a branch keeper merges a moved base into the open pull requests of idle tasks itself or tells the task at once which files conflict; the guest's contract digest stands next to its version, the audit actions of the contract test are collected, and the merge lane runs the tests a merge touches before the full suite

Implements HOT-43 ("mir ist überhaupt nicht klar warum das so lange dauert, scheint mir ein bug zu sein") and
[E-19](../KONZEPT.md#e-19) (exclude the class, not the case), with [E-25](../KONZEPT.md#e-25) (no new protective
checks: what is left out of a commit is what `git` never adds either). Builds on ADR-084 (fixing conflicts by a merge
commit), ADR-015 (commits through the Git Data API) and ADR-070 with its addendum HOT-28 (continuations of the
platform).

## Context

Findings of 2026-12-01 for #320 (task branch `ad5f2026-orchestrator-hosted`):

- 09:01 and 09:02 UTC: the merge commit with develop was refused twice with `size_exceeded` ("The commit changes more
  than 500 files"). Develop brought 354 files since the merge base, 13 of them changed on both sides; the merge commit
  counts only new content (ADR-084 §4), so the real changes stayed far below 500. The rest were files the workspace held
  and no tree did: the session ran the tests in its work VM and brought files back (`workvm_sync from_vm`), compiled
  Python files among them. The runner exports the workspace without `git` and committed every file it found as new.
  Commit `985081a9` of the same task at 11:44 carried 29 `__pycache__` files that way (`.gitignore` lists
  `__pycache__/` and `*.py[cod]`). The 13 files both sides changed also counted: a clean line merge gives a blob
  neither side has.
- `github.merge_base` took 1:42 at 08:49 alone, 2:16 at 09:17 with two at once and 8 to 31 minutes between 11:23 and
  12:23 with about ten at once; the two of 12:39 and 12:45 never ended, and commits took about 20 minutes from 12:10 on
  (18 s at 08:55). Every call exported the workspace (11 268 files), downloaded and rewrote the head's and the base's
  tarballs (the whole repository twice) and imported the whole result - all in the runner's one process, so each walk
  slowed down every other one.
- After the push at 11:59 five pull requests landed on develop; #320 conflicted again and nobody knew until a person
  looked. The person then merged by hand with local `git` in a few minutes; the five conflicts were mechanical:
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
  `.DS_Store` is never added by `github.commit` (`commit.new_tree`). An artefact the parent tracks stays a normal file.
  The workspace digest of `merge_prep` leaves them out too, so they make no workspace dirty for `github.merge_base`.
- **Merge commit** (`merge_commit.plan`): the new content (`upload`, as before scanned and uploaded) and the counted
  paths (`counted`) are apart: only a path whose blob is not the merge result the preparation stored counts for the
  500 files, 10 MiB and 50 MiB - the session's own changes on top of the merge, resolved conflicts included. What the
  base brings, also as a clean line merge, never counts.

### 2. `github.merge_base` in seconds

- The pre-check's export of the workspace stays in the operation's scratch directory; the executor takes the head's
  contents from there. Only while more than 1 000 contents are missing (an empty or discarded workspace) it reads the
  head's tarball, and the base's only if still more are missing; the rest - usually just what the base changed - comes
  with `GET /git/blobs`, eight at once. For #320 that is one export, a few hundred small reads and one import instead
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
  export and import; the others wait in the order they came (logged with the time waited). Each then runs at the
  speed of one.

### 3. The platform keeps task branches current (`github.keeper`)

- Every 120 s the runner looks at the open pull requests its tasks opened (`github.create_pull_request`, not from a
  fork) whose task still has a live main session. A base tip seen before costs one ref read.
- It acts only while that session is `idle` or `suspended`, never during a turn, with the identity the task's
  operations would use for the person of the session's last turn (ADR-078 resolution, the acting user of HOT-28's
  continuations), within the workgroup's repository list and never on a protected branch.
- The merge is computed as `github.merge_base` computes it, from the three trees and the contents of the files both
  sides changed only.
  - **Conflicts**: the task is told at once, with the list of conflicting files (up to 50 named).
  - **Clean, and the workspace is exactly the branch head** (the session is idle, no merge prepared or unpushed, a fresh
    export equals the head): the keeper commits the merge itself through the Git Data API (parents head and base tip,
    GitHub's tree checked against the computed one), moves the branch by fast-forward only, imports the merged files
    into the workspace and remembers it as clean at the merge commit. The task is told what was merged.
  - **Clean, but the workspace holds work that is not on the branch** (or the session is suspended): nothing is merged
    over it; the task is told to merge once its work is pushed.
- The notice is a platform prompt with its own sender line (`speaker.PLATFORM_BRANCH`: the platform, not a person, a
  notice and no new instruction), stored with the person of the last turn (cause `branch`, runner migration
  `0048_branch_keeper`) like the continuations; a suspended session is resumed for it.
- Every base tip is one action and one notice per session and pull request (`runner.branch_keeper`).
- The keeper's merge commit is not signed: it carries the base's commits and no change of the task.

### 4. Derived files without conflicts

- `contracts/VERSION` (computed since #333) and the ADR index (one file per ADR since #336) stay as they are.
- **Guest version**: the digest of the guest's contracts stands in `src/agent_guest/__init__.py` next to
  `__version__` (`CONTRACTS_DIGEST`); the table of the test is gone. Two pull requests that change guest contracts
  conflict in these two lines only, and the resolution is mechanical: the base's lines, then
  `python scripts/guest_version.py --bump`.
- **Audit actions of the contract test**: `test_enums.py` collects every `<change>_AUDIT` constant itself; a change adds
  its constant and no longer extends one shared expression.

### 5. The merge lane

After a merge of the base into a branch the lane runs `make platform-test-affected` (the tests of the areas the merge
changed, `scripts/affected_tests.py`, plus the top-level tests; anything it cannot place selects all of
`tests/platform`); the full `make platform-ci` runs once, before the merge into the base.

### 6. No operation blocks the runner's event loop

Finding of 2026-12-01, about 14:50 to 15:30 UTC: not the VMs were slow but the runner. New agents needed 2 s, then
22 s, 130 s, 133 s and 551 s to `tools_ready` and finally timed out, operations stayed `pending`, `get_context` and
`list_operations` timed out, while large `github.merge_base` and `github.commit` operations ran (one with 944 files);
the runner measured the VM at 40 % load. The walks of these operations ran in threads of the daemon and held the
interpreter lock the event loop needs after every socket operation. The owner's rule: overload is always a bug,
there is no scarcity.

- **Worker processes** (`github.workers`, `spawn` like `contexts.offload` of HOT-40, four of them, a new pool after a
  worker died - that operation fails retryable): reading and checking a workspace export, rewriting a tarball, listing
  a plain tar with blob SHAs, taking wanted members of an archive into a blob store, writing the import tar of a merge
  and the secret scan of a commit. A worker gets paths and plain values; a refusal comes back as the same exception.
  The shutdown hook `github-workers` ends them with the daemon.
- **Threads** for what is short per call but grows with the repository: digests of the workspace, tree listings
  (`gitobj.flatten`), removing and trimming scratch directories, decoding and storing blobs, the tree SHA and entries of
  the keeper's merge and the encoding of the git tree of a checkpoint base (`contexts.gittree`, also inside its
  transaction).
- Tests: the building blocks of the walks fail in the daemon's process and checkout, merge base, merge commit and a
  merge from the tarballs still succeed; during a merge base of a repository with 4 000 files the loop answers a ping
  every 20 ms, never later than one second.

## Consequences

- A merge commit of a large base into a long-running branch is refused only for the branch's own changes.
- A merge base of #320's size reads a few hundred contents instead of the repository twice, and under load the walks
  wait for each other instead of slowing each other down; a stuck merge ends after 10 minutes.
- An idle task's branch follows its base by itself; a task learns of a conflict within one round (two minutes), not when
  somebody looks.
- However many merges and commits run at once, the daemon's loop keeps answering agents, prompts and the hub.
- A session that changes guest contracts runs `scripts/guest_version.py --bump` instead of editing a table.
- Not covered: a conflict in content both sides changed still needs the session; the keeper does not act on a pull
  request of a fork, on a task without a live main session or while a turn runs.
