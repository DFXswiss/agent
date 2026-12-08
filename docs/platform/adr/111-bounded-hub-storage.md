# ADR-111: A checkpoint holds only what git does not hold

Status: Accepted (2026-11-30)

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
  `AGENT_HUB_CONTEXT_CLOSED_DAYS` (default **2** since the addendum of 2026-12-08, 30 before) days after closing (job
  `storage.context_retention`, hourly, one object per transaction; the delete repeats the condition in the same
  statement, so a task reopened meanwhile keeps them). Reason: the hub's copy of a closed task's checkpoint only
  serves a reopening on *another* device - the device that ran the task keeps the newest checkpoint of every task in
  its own cache (`agent_runner.contexts.checkpoint`, "Cache") - and the 30 days held 28 of the 42 GB of live
  checkpoints (addendum). **Reopening**: a prompt to a closed task continues the original conversation as before
  (ADR-072 §1) on the device that ran it, and within the window on any device; otherwise the new main session takes
  the documented path `context_missing` - it reads the task's messages, and its repositories are where the task left
  them on GitHub (branch, pull request). Idle and failed tasks keep their checkpoints: they are not ended ("Retry" and
  the next prompt continue them).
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
  newest `AGENT_HUB_LOG_KEEP` per task, and, since part 2, gone with the checkpoints of a closed task
  (`AGENT_HUB_CONTEXT_CLOSED_DAYS`, section 1).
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
  and give the checkpoints of closed tasks back after `AGENT_HUB_CONTEXT_CLOSED_DAYS` (2 days since the addendum). Existing full checkpoints are replaced by small ones as
  the tasks go on (one per task since part 2) or go with the cleanup.
- No terminal recording is available any more (E-46); the session's conversation and tool calls are. The deletion
  cannot be undone except from a backup taken before it. New hub migration 0051 (`hub.event_pruned`, `hub.prune_terminal`); new setting
  `AGENT_HUB_TEXTFILE_DIR`; new alert rule `agent-hub-database-per-task`.
- A restore on another device depends on a checkout by the session for the committed files; on the device that took the
  checkpoint nothing changes for the session. The runner keeps encrypted copies of those files, bounded like its cache.
- New setting `AGENT_HUB_CONTEXT_CLOSED_DAYS`; new runner table `runner.git_tree` (migration 0043); new member
  `git.json` of the context archive (an older runner refuses such an archive at a restore and takes the reported
  emergency path, `context_invalid`, ADR-072 §7: runners are updated together).

## Addendum of 2026-12-08: why the bounds did not hold, and the fix

**Measured** on the production hub on 2026-12-08 (read-only; database 99 GB, 39 GB on 2026-12-04, 11 GB on
2026-11-30): `hub.context_chunk` 78 GB, of which 77 GB TOAST, while its live chunks hold 43 GB (`sum(pg_column_size)`)
and `hub.context_object` sums to 42 GB - 962 complete checkpoints (42.2 GB) and 21 450 complete logs (1.1 GB). TOAST
statistics: 13.1 million live and 1.7 million dead rows, 32 autovacuum runs. `hub.event` 14 GB (6.6 GB TOAST, no dead
rows), `hub.audit` 4.5 GB, `hub.outbox_receipt` 0.9 GB. The live checkpoints by task state: closed 28.1 GB (766
tasks; 26 GB of them closed within the last 7 days), idle 9.1 GB (133), starting 2.7 GB (22), working 2.3 GB (38),
failed 0.2 GB (3). The largest single checkpoints are 1.6, 1.3 and 0.5 GB; one task committed a 1.35 GB checkpoint
every ten minutes while it worked (audit `session.context_saved`, 2026-12-05).

**Why the bounds of this ADR did not hold.** The rule "one checkpoint per task" holds (only tasks with a pinned
predecessor hold two). Two things grow beside it:

1. *Dead space.* Every save writes the whole archive again and the commit deletes the one it supersedes, so the table
   turns over gigabytes per hour while a few large tasks work. The server's autovacuum vacuums a table only after
   `autovacuum_vacuum_scale_factor` (0.2) of its rows are dead - for 13 million TOAST rows about 2.6 million rows, 5 GB
   - so the file grows to the high-water mark of live plus not yet vacuumed chunks and never shrinks: 35 GB of the
   78 GB are free or dead space.
2. *Closed tasks.* The 30 days of section 1 kept every checkpoint of a closed task for a month; with about 90 closed
   tasks a day and about 40 MB each (some several hundred MB) that is 28 of the 42 GB of live checkpoints.

**The rule** (what the hub keeps of `context_object` and `context_chunk`):

- an open task (`working`, `starting`, `idle`, `failed`, any state but `closed`): its newest complete checkpoint, a
  checkpoint pinned for a successor that has none of its own, and its newest `AGENT_HUB_LOG_KEEP` logs - for as long
  as the task is open (unchanged);
- a closed task: the same for `AGENT_HUB_CONTEXT_CLOSED_DAYS` = **2** days after its close, then nothing; a reopening
  restores from the cache of the device that ran it, elsewhere it takes `context_missing` (section 1);
- an upload without a chunk for 6 hours goes (unchanged);
- the space of what goes is reused at once: migration `0080_context_chunk_autovacuum` vacuums `hub.context_chunk`
  after 100 dead rows and its TOAST table after 100 000 dead rows (about 200 MB) instead of a fifth of the table.

No live or resumable session loses a checkpoint it needs: an open task keeps its newest, and the deletion of a closed
task's repeats the "closed before the cutoff" condition in its own statement (a reopening wins).

**Expected size.** Live checkpoints of open tasks 14.3 GB (measured), closed tasks within two days about 7.5 GB (26
GB per 7 days), logs about 0.6 GB: about 22 GB of live chunks; with prompt vacuums the file stays within about the
largest checkpoint in flight (1.6 GB) plus the 200 MB threshold above that - about 24 GB instead of 78 GB, and it
follows the open work instead of the calendar. The database as a whole: about 24 GB of checkpoints, 14 GB of events,
4.5 GB of audit and about 2 GB of the rest - about 45 GB after the reclaim, against 99 GB.

**Rollout.** (1) Deploy the hub: `agent-hub migrate` applies `0080_context_chunk_autovacuum` (storage parameters
only, a `SHARE UPDATE EXCLUSIVE` lock for the moment of the change, no rewrite). The hourly job
`storage.context_retention` then deletes the checkpoints and logs of tasks closed more than two days ago, 500 objects
per pass, oldest ID first - about 600 checkpoints (20 GB) and 10 000 small logs, a day of hourly passes. To take them
at once: `agent-hub storage-cleanup --phase
contexts` (runbook hub-storage, section 3), one object per transaction; at the measured 20 GB about 10 to 20 minutes,
bound by the disk's write rate for the TOAST deletes. (2) Give the space back: `agent-hub storage-reclaim --table
context_chunk` as the owner - `VACUUM FULL` copies the live chunks (about 22 GB) into a new file, so the disk needs
that much free room, and holds the table's exclusive lock for about a minute per GB, 20 to 25 minutes in which
checkpoint uploads wait and are retried by the runners; without that room or that pause use `--plain`, and the space
is reused instead of given back. The backup takes accordingly less time afterwards.

**Not changed here.** `hub.event` (14 GB): which kinds fill its 6.6 GB of TOAST is not measured yet (query Q6 of the
task, a full scan); the prepared `--phase browser` (section 2) stays the owner's decision. The size of single
checkpoints (up to 1.6 GB: workspace content that git does not hold) is bounded by the runner's workspace limit
(4 GiB) and the hub's `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES` (8 GiB) as before.

## Deviation from DESIGN.md
None beyond ADR-001.
