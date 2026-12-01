# ADR-111: A checkpoint holds only what git does not hold

Status: Accepted (2026-11-30)

Changes the checkpoint content of [ADR-072](072-session-context-resume.md) §2 and §6. Keeps the zero-knowledge hub of
[ADR-003](003-zero-knowledge-hub.md) and the restore rules of ADR-072 §7 and [ADR-087](087-device-failure.md) §3.

## Context
The hub database grew from 11 GB to 14 GB between 13:45 and 17:25 UTC on 30 November (HOT-37, measured read-only);
the data disk of the hub is 95 % full. The largest table is `hub.context_chunk` (8.2 GB): every context checkpoint is
a complete archive of transcript and workspace (14 to 18 MB each), and the workspace is mostly repositories checked out
from GitHub, whose files GitHub holds already. Of the checkpoints 2.4 GB belonged to closed tasks, 1.8 GB to idle and
1.5 GB to failed ones, 0.1 GB to running ones; no task held more than `AGENT_HUB_CONTEXT_KEEP` (3). Nothing removed
the checkpoints of tasks closed long ago. The owner's requirement: **only what git does not already hold is stored in
the database.**

## Decision

### 1. Checkpoints: the transcript, a git reference and only what git does not hold
- **What the runner knows.** The workspace keeps repositories as plain trees: `github.checkout` imports a commit,
  `github.commit` and `github.push` write to GitHub. The runner records per session and repository directory the
  commit and the blob of every path (`runner.git_tree`, runner migration 0043): the checkout writes the checked-out
  commit, a commit its tree (not yet a base), and the push of that commit makes it the base, with its branch.
- **What a checkpoint holds.** Before sealing, the runner rewrites the guest's archive
  (`agent_runner.contexts.gitpart.reduce`): every file whose content is the blob of the base commit is left out, and so
  is every untracked directory of a fixed list of rebuildable ones (`node_modules`, `.venv`, `__pycache__`,
  `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.tox`, `.nox`) below which git tracks nothing. What a `.gitignore`
  ignores otherwise stays (`.env`, notes, build output a session made on purpose): git does not hold it. In place of
  what was left out the archive carries `git.json`: repository, branch, commit, the commit's `{path: blob}`, the paths
  the workspace deleted and the rebuildable directories left out. What stays is the transcript and exactly what git
  does not hold: the changed files of tracked paths (whole files, not diffs, so a restore never depends on applying a
  patch), the new untracked files and the files of commits that are not pushed yet (GitHub holds those objects, but no
  branch names them; the archive carries their content like a bundle of exactly those commits). A clean, pushed
  workspace gives a checkpoint of the transcript and the reference only. The log line `checkpoint_taken` names per
  checkpoint the workspace bytes before and the stored bytes after (`workspace_bytes`, `stored_bytes`, `git_files`,
  `git_bytes`, `rebuildable_files`, `rebuildable_bytes`).
- **Restore.** The runner expands the archive before it stages it (`gitpart.expand`): the committed files come from
  copies the device kept when it left them out of a checkpoint - encrypted with a key of the runner's storage key,
  content-addressed by blob, bounded like the checkpoint cache (`<home>/contexts/blobs`); then the archive's changes
  and deletions apply. The guest receives a complete workspace as before; the restored session takes the bases over,
  so its own checkpoints leave the repositories out again. Every copy a repository needs is read and checked before the
  copy starts, under a shared lock of the store that the cache eviction respects. **When a copy is missing or damaged**
  (another device after a failure, ADR-087; an evicted or broken copy) the runner does not fetch from GitHub on its
  own: a GitHub token is opened only for an operation of the session (ADR-070). The restore then puts that
  repository's changes below `restore-pending/<dir>/` (deleted paths in `restore-pending/<dir>.deleted`), reports the
  workspace `partial` and tells the session in its note which commit and branch to check out with `github.checkout`
  before it moves its changes back. A missing copy never fails the restore: the transcript and the changes always come
  back. The note also names the rebuildable directories left out, to install or build again.
- **Incremental checkpoints.** With the reference a checkpoint is incremental against git: its size is the size of the
  session's own work, not of the repository. Deltas between two checkpoints are not adopted: each checkpoint is sealed
  under a key of its own (ADR-072 §3), the hub cannot share chunks without learning which parts of two workspaces are
  equal, and a chain of deltas would have to be kept whole until the next full checkpoint.
- **How many.** `AGENT_HUB_CONTEXT_KEEP` is **1** per task since part 2 (the owner's rule of 1 December: only what a
  continuation needs is kept, and it needs the newest checkpoint; part 1 kept 3 as a fallback). A newest checkpoint
  that does not restore takes the documented emergency path (`context_missing`, ADR-072 §7), as before when all three
  failed; the runner's local cache keeps the previous one on the device that took it. A checkpoint the hub pinned for a
  successor after a device failure (`session.restore_object`, ADR-087 §3) is never pruned before that successor has completed one of its
  own.
- **Closed tasks.** A closed task is not continued unless someone reopens it with a prompt. Its checkpoints are deleted
  `AGENT_HUB_CONTEXT_CLOSED_DAYS` (default **30**) days after closing (job `storage.context_retention`, hourly, one
  object per transaction; the delete repeats the condition in the same statement, so a task reopened meanwhile keeps
  them). Reason: a follow-up of a closed task - a review comment, a failed release - comes within
  days; four weeks cover a review cycle and a release with margin, and with the reference the checkpoints of that
  window are small. **Reopening**: a prompt to a closed task within the window continues the original conversation as
  before (ADR-072 §1); after it the new main session takes the documented path `context_missing` - it reads the task's
  messages, and its repositories are where the task left them on GitHub (branch, pull request). Idle and failed tasks
  keep their checkpoints: they are not ended ("Retry" and the next prompt continue them).
- **One-time cleanup.** `agent-hub storage-cleanup` applies the rules once to the stored backlog, beside the running hub,
  as its writer role: the checkpoints beyond `KEEP` and those of tasks closed `AGENT_HUB_CONTEXT_CLOSED_DAYS` ago (or
  `--closed-days` ago, for an operator who must free space sooner), one object per transaction with a pause between
  batches; it prints the size of the database and of every table before and after.
- **Giving the space back.** `agent-hub storage-reclaim` runs `VACUUM (FULL, ANALYZE)` table by table as the owner,
  each statement with a `lock_timeout` (default 5 s; a busy table is skipped and reported). Chosen over `pg_repack`:
  after the cleanup the checkpoint tables hold little, so the exclusive lock lasts about a minute per GB that remains,
  while `pg_repack` needs a server extension installed by a superuser and a client of the server's exact version.
  `--plain` (`VACUUM` without `FULL`) takes no exclusive lock and needs no extra disk; the space is then reused by the
  table instead of given back.

## Consequences
- The checkpoint tables stop growing with the size of the repositories; they grow with the work done in the sessions
  and give the checkpoints of closed tasks back after 30 days. Existing full checkpoints are replaced by small ones as
  the tasks go on (at most three per task) or go with the cleanup.
- A restore on another device depends on a checkout by the session for the committed files; on the device that took the
  checkpoint nothing changes for the session. The runner keeps encrypted copies of those files, bounded like its cache.
- New setting `AGENT_HUB_CONTEXT_CLOSED_DAYS`; new runner table `runner.git_tree` (migration 0043); new member
  `git.json` of the context archive (an older runner refuses such an archive at a restore and takes the reported
  emergency path, `context_invalid`, ADR-072 §7: runners are updated together).

## Deviation from DESIGN.md
None beyond ADR-001.
