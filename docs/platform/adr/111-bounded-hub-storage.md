# ADR-111: A checkpoint holds only what git does not hold

Status: Accepted (2026-11-30); addendum 2026-12-07 (no Git bundles, data volume alert, autovacuum); addendum
2026-12-08 (no file history, 32 MiB per checkpoint)

- [KONZEPT](../KONZEPT.md): –
- Deviates from DESIGN.md: no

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

### 2. No terminal recording is kept (part 2, rule E-46)
The owner's rule of 1 December: *what is a copy, derivable or only passing through is not kept.* The
`session.terminal` events are the screen bytes of a session. What the session did is kept already, in a form a person
reads: the conversation (`session.output`), every tool call with its result (`session.tool`) and the file changes
(`session.file`). The recording is a second copy of the same work - 3.4 million events and 3.9 GB of the 6.4 GB event
table, against 10 MB for all conversations. Rule E-46 (merged with #349): no terminal recording is kept, and the stored
ones are deleted completely (on 1 December the production hub held about 4.35 million of them, about 8 GB with their
indexes). Since E-46 (#357) the guest records nothing, the runner forwards nothing and the hub refuses the kind
(`kind_not_allowed`), so nothing new arrives. An earlier draft of this part kept a window while the session lived; E-46
replaces it, and no job keeps deleting: the operator removes **every** stored `session.terminal` event, of live and
ended sessions alike, with one run of `agent-hub storage-cleanup --phase terminal` after the deployment
(`agent_hub.storage.terminal`: session by session, then whatever has no session the hub knows).
The run removes them through `hub.prune_terminal` (hub migration 0051), the only way out of the append-only event
table: a `SECURITY DEFINER` function that deletes only `session.terminal` rows and adds count, XOR of the `scope_seq`
and bytes of what it removed to `hub.event_pruned`. An earlier draft also required the audit job's cover (ADR-063 §4);
since E-46 the job no longer summarises the kind, so that condition protected nothing and could keep an event above the
cover for ever - it is gone, and every stored terminal event is deletable. The trigger `hub.refuse_change` lets exactly
that delete through; every other change of an append-only row is refused as before. Every kept event keeps its
signature. The org export carries `event_pruned`, and the restore checks that the kept events of a scope and the
pruned count make up its head and that the XORs match (`agent_hub.backup.restore.verify_events`): no other event can be
missing unnoticed. The web treats a seq a pull does not return as an event it does not read
(`web/src/core/net/sse.ts`), the runner's pull never asks for terminal output.

Prepared, not decided: the pictures of the platform browser. A `browser.action` event carries the JPEG of the page
after the action (ADR-085). `hub.prune_browser` (migration 0051) removes such events the same way and into the same
account, and `agent-hub storage-cleanup --phase browser` runs it; no default run includes that phase, no job calls
it, and the browser keeps recording. Whether these pictures go is the owner's decision.

### 3. No full copies of outputs; passing-through rows go (part 2)
- **Tool calls and file changes**: the runner caps a tool's `input`, `result_summary`, `input_summary` and a file's
  `patch` at 8192 characters (`agent_runner.sessions.clip.cap`, marked). The full content stays in the session's
  transcript, its workspace and git. **`workvm.run`** keeps the first 2048 and the last characters of a job's output
  (8192 in all); a longer output is captured whole as the run's log object (ADR-080), whose retention applies: the
  newest `AGENT_HUB_LOG_KEEP` per task, and, since part 2, gone 30 days after the task closed.
  Stored events are sealed: the hub cannot shorten what is already stored (434 MB of `session.tool`, 160 MB of
  `session.file`, 63 MB of `workvm.run` stay); the caps act on everything new.
- **Checkpoints**: `AGENT_HUB_CONTEXT_KEEP` 1 (section 1).
- **Outbox receipts**: a receipt only answers a resend of its item, and a device resends only what it has not seen
  acknowledged (`device_stream.last_origin_seq`). Receipts below that position go an hour after they were stored (7
  days before), every 10 minutes in batches; a resend of a pruned item is answered `replayed` as before (ADR-030).
- **Raw metric samples**: 7 hours (48 before); the 5-minute rollups stay 90 days. The charts of 6 hours and less read
  the raw samples, 24 hours and more the rollups. The hour above the longest raw chart is a margin: the web's window
  ends up to a step after the browser's clock and reaches the hub later, and the hub checks the start against its own
  clock (a retention of exactly 6 hours refused such a request with `400 /step`).

### 4. The lock against relapse (part 2)
- **Every table has a named bound** (`agent_hub.storage.bounds.BOUNDS`: `retention`, `latest`, `entity` or `record`
  with its rule). `tests/platform/hub/storage/test_bounds.py` fails for a table of the migrated schema without an
  entry, and for a table that grows with time (`event`, the checkpoint tables, receipts, samples, rollups) without a
  `retention`: a new table cannot be merged without its rule.
- **Database size per active task**: the job `storage.textfile` writes `agent_hub.prom` every minute into
  `AGENT_HUB_TEXTFILE_DIR` (the hub host's node_exporter textfile directory, like the runner's file) with the database
  and table sizes, the active (not closed) tasks and `agent_hub_database_bytes_per_active_task`. The alert rule
  `agent-hub-database-per-task` fires when that stays above 50 MiB for 30 minutes.
- **The measured test** `tests/platform/hub/storage/test_measured_sizes.py` fills a hub like the production hub of
  1 December at 1/100 and asserts what the cleanup and the reclaim leave.

### 5. The audit of reads (part 2, a review without a change)
Every authenticated read writes `read.<resource>` before its answer leaves the hub (03-api.md §1, [KONZEPT §8 Punkt 6](../KONZEPT.md#k-8-b6)
"Lesezugriffe protokolliert"), and ADR-063 §3 already counts the repeats of one read key within 300 s in one
`audit.repeat` row. A summary per reader and hour would drop which pages and filters were read within the hour - the
query fingerprint is part of the read key on purpose (ADR-063 §3) - and would need a new decision against P6; the
chain is never shortened (ADR-063). The audit table (224 MB, 300 000 rows) is the hub's record and stays; nothing is
changed. Its growth is one row per distinct read in five minutes, not per request.

### 6. Measured (part 2)
`test_measured_sizes` at 1/100 of the production hub of 1 December, sizes after `VACUUM FULL` before and after the
cleanup (`--closed-days 1`): `context_chunk` 102.6 → 13.8 MB, `event` 74.4 → 18.2 MB, `outbox_receipt` 6.3 → 0.08 MB,
`metric_sample` 4.3 → 0.6 MB; together 187.6 → 32.8 MB. What remains: one checkpoint per open task, still the full
archive of before part 1 until the task takes its next (reduced) checkpoint; the sealed tool, file and run events
already stored (no terminal event remains, rule E-46). At full size that is about 3.3 GB right after the cleanup, plus
the audit (224 MB), going down as the open tasks take new checkpoints; growth from then on is the tasks' own work.

## Consequences
- The checkpoint tables stop growing with the size of the repositories; they grow with the work done in the sessions
  and give the checkpoints of closed tasks back after 30 days. Existing full checkpoints are replaced by small ones as
  the tasks go on (one per task since part 2) or go with the cleanup.
- No terminal recording is available any more (E-46); the session's conversation and tool calls are. The deletion
  cannot be undone except from a backup taken before it. New hub migration 0051 (`hub.event_pruned`, `hub.prune_terminal`); new setting
  `AGENT_HUB_TEXTFILE_DIR`; new alert rule `agent-hub-database-per-task`.
- A restore on another device depends on a checkout by the session for the committed files; on the device that took the
  checkpoint nothing changes for the session. The runner keeps encrypted copies of those files, bounded like its cache.
- New setting `AGENT_HUB_CONTEXT_CLOSED_DAYS`; new runner table `runner.git_tree` (migration 0043); new member
  `git.json` of the context archive (an older runner refuses such an archive at a restore and takes the reported
  emergency path, `context_invalid`, ADR-072 §7: runners are updated together).

## Addendum (2026-12-07): the disk ran full
On 7 December the data disk of the hub (100 GiB) ran full and PostgreSQL stopped. Almost all of it was
`hub.context_chunk`: 55 GB with its TOAST table for 35 GB of live checkpoints. New checkpoint bytes went from below
1 GB a day (24 to 30 November) to 7.9 GB on 3 December and 11 GB by 14:00 UTC on 7 December; 651 closed tasks held
24 GB, and single checkpoints reached 1.3 GB. The measures below bound what the hub receives and watch its disk; none
of them makes the hub delete anything it does not delete today ([KONZEPT E-66](../KONZEPT.md#e-66), the same day: the
hub does not delete). A shorter retention of closed tasks (7 instead of 30 days) and removing a refused upload at the
refusal instead of after 6 hours were proposed and are left out: both would delete more, and E-66 leaves the
existing deletion points to the owner ([Offene Abweichungen](../KONZEPT.md#d-offen)).

1. **Retention of closed tasks: unchanged.** `AGENT_HUB_CONTEXT_CLOSED_DAYS` keeps its default of 30 days (section 1).
2. **A refused checkpoint stays on its device.** `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES` bounds one checkpoint (32 MiB
   since the addendum of 2026-12-08 below; 500 MiB was proposed here first). The hub refuses the chunk that would
   cross it (`413 quota_exceeded`, `detail.quota {scope: "object", limit, used}`) and writes the audit row
   `session.context_refused`; what the upload stored before goes, as for every interrupted upload, after 6 hours
   without a chunk (`contexts.expire`). The runner ends the object `refused` (log line `upload_refused`; the session's
   checkpoint is not saved at the hub, the device keeps its local copy) and keeps the limit for that session, so its
   later checkpoint above it is not sent at all (`upload_skipped`, `ContextEnv.object_limits`; addendum 2026-12-08 below, point B). The hub
   cannot refuse before the first chunk: it learns the size only at the commit.
3. **No Git bundles in a checkpoint.** The hub cannot read a checkpoint (ADR-003), so the cause of the jump since
   3 December is found in the code, not measured: it matches in time the A38 flow in which sessions fetch
   `github.bundle` (HOT-58; ADR-552 and ADR-655 of 3 and 4 December). The bundle - one pack of a repository's whole
   history, already compressed, so gzip does not shrink it - lies in
   `bundles/<owner>/<name>/git.bundle` of the workspace, outside every repository directory, so the reduction of
   section 1 kept it in every checkpoint; and a session without a base (one that only fetched a bundle, a review)
   was not reduced at all. `gitpart.reduce` now runs for every archive and leaves out `bundles/` (`gitpart.BUNDLES`);
   `checkpoint_taken` names `bundle_files` and `bundle_bytes`. Everything below `bundles/` is left out, also a file a
   session put there itself: the directory belongs to `github.bundle`. The restored session is not told which bundles
   are missing (its restore note names only the rebuildable directories); it finds a bundle missing when it uses it
   and requests `github.bundle` again, which the platform does not deduplicate.
4. **The data volume is watched.** `AGENT_HUB_DATA_VOLUME_DIR` names a directory on the database's file system (a
   read-only mount in the hub's container suffices); the job `storage.textfile` writes its size, free bytes and used
   ratio into `agent_hub.prom`. Rules `agent-hub-data-volume-warning` (above 80 % for 10 minutes) and
   `agent-hub-data-volume-critical` (above 90 % for 5 minutes).
5. **Autovacuum of the checkpoint tables** (hub migration `0104_context_chunk_autovacuum`): scale factor 0.02 and
   threshold 1000 on `context_chunk`, its TOAST table and `context_object`, cost limit 2000 on the chunks. Storage
   parameters only: no rewrite, no `VACUUM FULL`, a lock that blocks neither reads nor writes.

Unchanged: one checkpoint per task (`AGENT_HUB_CONTEXT_KEEP` 1), deleted in the commit of its successor; idle and
failed tasks keep theirs.

## Addendum 2026-12-08: a checkpoint holds no copies of files (rule E-67)
**Measured cause** (production hub, 2026-12-08): context checkpoints were 78 of the 99 GB of the hub database. The
largest checkpoint (1585 MiB) was 95 % Claude Code's `file-history/<id>/` (1.5 GB: 732 copies of files, one before
each edit). The checkpoints of closed tasks were 30 GB, kept 30 days by section 1; the object limit was 8 GiB, so
nothing stopped such a checkpoint. The owner's rule ([E-67](../KONZEPT.md#e-67)): the hub stores what it needs for
its work, and nothing twice - what GitHub holds or the database holds already is not stored again. Asked on 2026-12-08
whether the hub should delete a closed task's checkpoints at once, the owner answered: „wir löschen nichts!“ This
addendum therefore deletes nothing and changes no existing deletion: rule [E-66](../KONZEPT.md#e-66) holds, and the
retention of section 1 (30 days after the close, the logs with them) stays as it is, an open deviation of E-66. It only
stops the hub from storing what it does not need. Two changes:

- **A. The guest no longer exports `file-history`.** `agent_guest.contexts.export_context` leaves out
  `file-history/<claude_session_id>/` (it changes ADR-072 §2). The copies Claude Code keeps before each edit are no
  part of the conversation; the files themselves are in the workspace (whose checkpoint part holds only what git does
  not, section 1) or on GitHub. The resume needs only the conversation file (the spike of ADR-072 §2); what a restored
  session lacks is Claude Code's rewind of file edits made before the restore. The runner drops the same directory
  from the archive of an older guest before sealing (`agent_runner.contexts.gitpart`,
  `agent_runner.contexts.checkpoint`). The guest's `stage` still accepts `transcript/file-history/<id>/`, so an older
  checkpoint restores as before.
- **B. The object limit of a checkpoint defaults to 32 MiB; a log keeps its own limit.**
  `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES` defaults to 33554432 (8 GiB before), the value the production hub runs with. A
  larger checkpoint is refused as before (`413 quota_exceeded`, scope `object`) and stays on its runner device: the
  runner keeps its local copy and reports it (ADR-072 §6). Refusing to store is no deletion; the refusal writes the
  audit row `session.context_refused` as before and removes nothing. A later checkpoint of the same session above that
  limit is not sent again: the runner keeps it local the same way (`upload_skipped`, ADR-072 §6), so each such session
  is audited at its first refusal and does not send 30 MiB every 10 minutes for nothing. The limit bounds checkpoints
  only: a log (ADR-080, up to `AGENT_RUNNER_LOG_MAX_MIB`, 256 MiB) has its own object limit
  `AGENT_HUB_LOG_MAX_OBJECT_BYTES` (default 8 GiB, the former shared limit, so logs are unchanged); a refusal names the
  limit that applied.
- **C. A checkpoint holds no bundle of `github.bundle`** (owner's decision of 2026-12-09). The runner leaves
  `bundles/<owner>/<name>/git.bundle` out before sealing and keeps its directory (`agent_runner.contexts.gitpart`):
  GitHub holds its commits, and one bundle of this repository (44 MB, gzip does not shrink it) is above 32 MiB on its
  own. A restore names every bundle it left out in the restore note, to fetch again with `github.bundle` before a
  clone (`archive.Context.bundles`, `restore.pending_text`); nothing else reads the file (the A38 hold and the
  public-repository check read the operations). The log line `checkpoint_taken` counts it (`bundle_files`,
  `bundle_bytes`).

No migration and no change of the hub API or the contracts; the guest and the runner leave the file history out
(ADR-072 addendum 2026-12-08). Nothing is deleted: the checkpoints already stored stay under the rules of section 1,
and nothing of E-66 is decided here.

## Deviation from DESIGN.md
None beyond ADR-001.
