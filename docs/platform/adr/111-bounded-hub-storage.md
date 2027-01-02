# ADR-111: A checkpoint holds no workspace (until 2026-12-12: only what git does not hold)

Status: Accepted (2026-11-30); addendum 2026-12-07 (data volume alert); addendum 2026-12-08 (dead space and
autovacuum, no file history, 32 MiB per checkpoint, no Git bundles); addendum 2026-12-12 (stored operations carry
no file contents); addendum 2026-12-14 (the visibility map of the routing's tables); the deletion rule of 1 December is replaced by
[E-66](../KONZEPT.md#e-66) (section 7, 2026-12-08); section 1 is sharpened by the owner's decision of 2026-12-12
([E-67](../KONZEPT.md#e-67), [ADR-072 addendum 2026-12-12](072-session-context-resume.md#addendum-2026-12-12-a-checkpoint-holds-no-workspace)):
**a checkpoint holds no workspace** - the hub stores no copies of code, git holds it.
Addendum 2026-12-15 (event contents): the stored event contents of before 2026-12-14 above 8192 sealed bytes go by
hand, each with a placeholder.
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-21, rule E-76, work package WP-00): the bound of the runner's log (`LOG_MAX_MIB`) is the hub's `log_max_mib` and the checkpoint interval (`CONTEXT_INTERVAL_SECONDS`) the hub's `context.interval_s`, sent in the device state's `decisions`.
Amended by [ADR-3022](3022-what-the-hub-stops-keeping.md) (2026-12-26): the archive of removed context chunks keeps 72 hours, and `session.hook` and `platform.read` stay 14 days.
Corrected 2026-12-27 (pull request #3401): the token files of the operator are no subscriptions any more ([ADR-538](538-a-runner-is-only-hardware.md) section 5a), so they add no readings and no samples.
Amended by [ADR-5898](5898-a-vm-leaves-nothing-and-a-session-lies-centrally.md) (2027-01-02, rule [E-112](../KONZEPT.md#e-112)) for the target design: the local files of a session are stored centrally, each once, outside the hub database; what git holds is kept as a reference, and git data lies in the Git mirror.
Section 1 describes the built state until steps 8, 9 and 10 of ADR-5898 are merged.

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67)
- Deviates from DESIGN.md: no

Changes the checkpoint content of [ADR-072](072-session-context-resume.md) §2 and §6.
Keeps the zero-knowledge hub of
[ADR-003](003-zero-knowledge-hub.md) and the restore rules of ADR-072 §7 and [ADR-087](087-device-failure.md) §3.

## Context
The hub database grew from 11 GB to 14 GB between 13:45 and 17:25 UTC on 30 November (HOT-37, measured read-only);
the data disk of the hub is 95 % full.
The largest table is `hub.context_chunk` (8.2 GB): every context checkpoint is
a complete archive of transcript and workspace (14 to 18 MB each), and the workspace is mostly repositories checked out
from GitHub, whose files GitHub holds already.
Of the checkpoints 2.4 GB belonged to closed tasks, 1.8 GB to idle and
1.5 GB to failed ones, 0.1 GB to running ones; no task held more than `AGENT_HUB_CONTEXT_KEEP` (3).
Nothing removed
the checkpoints of tasks closed long ago.
The owner's requirement: **only what git does not already hold is stored in
the database.**

## Decision

### 1. Checkpoints: the transcript and a git reference - no workspace
**Since 2026-12-12 a checkpoint holds no workspace** (owner: „agent hub soll keine code kopieren speichern, das macht
git“, [E-67](../KONZEPT.md#e-67); [ADR-072 addendum 2026-12-12](072-session-context-resume.md#addendum-2026-12-12-a-checkpoint-holds-no-workspace)):
it carries `context.json`, the transcript and `git.json` v2 - repository, branch, the newest pushed commit and an
unpushed commit after it, per repository directory, no file content and no blob list.
The guest exports no workspace;
the runner leaves every `work/` member of an older guest's archive out before it seals anything
(`agent_runner.contexts.gitpart.strip`), and nothing goes into the device's blob store any more.
What git does not
hold - uncommitted edits, files outside the repositories - is named by path and count (`unsaved`), never stored.
A
restored session checks its branches out again with `github.checkout`.
The bullets "What a checkpoint holds",
"Restore" and "Incremental checkpoints" below describe the checkpoints sealed until then (since then a checkpoint's
size is that of the conversation); they are still restored that way (nothing stored is
deleted, E-66).

- **What the runner knows.**
  The workspace keeps repositories as plain trees: `github.checkout` imports a commit,
  `github.commit` and `github.push` write to GitHub.
  The runner records per session and repository directory the
  commit and the blob of every path (`runner.git_tree`, runner migration 0043): the checkout writes the checked-out
  commit, a commit its tree (not yet a base), and the push of that commit makes it the base, with its branch.
- **What a checkpoint held until 2026-12-12.**
  Before sealing, the runner rewrote the guest's archive
  (`agent_runner.contexts.gitpart.reduce`): every file whose content is the blob of the base commit is left out, and so
  is every untracked directory of a fixed list of rebuildable ones (`node_modules`, `.venv`, `__pycache__`,
  `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.tox`, `.nox`) below which git tracks nothing.
  What a `.gitignore`
  ignores otherwise stays (`.env`, notes, build output a session made on purpose): git does not hold it.
  In place of
  what was left out the archive carries `git.json`: repository, branch, commit, the commit's `{path: blob}`, the paths
  the workspace deleted and the rebuildable directories left out.
  What stays is the transcript and exactly what git
  does not hold: the changed files of tracked paths (whole files, not diffs, so a restore never depends on applying a
  patch), the new untracked files and the files of commits that are not pushed yet (GitHub holds those objects, but no
  branch names them; the archive carries their content like a bundle of exactly those commits).
  A clean, pushed
  workspace gives a checkpoint of the transcript and the reference only.
  The log line `checkpoint_taken` names per
  checkpoint the workspace bytes before and the stored bytes after (`workspace_bytes`, `stored_bytes`, `git_files`,
  `git_bytes`, `rebuildable_files`, `rebuildable_bytes`).
- **Restore of such a checkpoint.**
  The runner expands the archive before it stages it (`gitpart.expand`): the committed files come from
  copies the device kept when it left them out of a checkpoint - encrypted with a key of the runner's storage key,
  content-addressed by blob, bounded like the checkpoint cache (`<home>/contexts/blobs`); then the archive's changes
  and deletions apply.
  The guest receives a complete workspace as before; the restored session takes the bases over,
  so its own checkpoints leave the repositories out again.
  Every copy a repository needs is read and checked before the
  copy starts, under a shared lock of the store that the cache eviction respects.
  **When a copy is missing or damaged**
  (another device after a failure, ADR-087; an evicted or broken copy) the runner does not fetch from GitHub on its
  own: a GitHub token is opened only for an operation of the session (ADR-070).
  The restore then puts that
  repository's changes below `restore-pending/<dir>/` (deleted paths in `restore-pending/<dir>.deleted`), reports the
  workspace `partial` and tells the session in its note which commit and branch to check out with `github.checkout`
  before it moves its changes back.
  A missing copy never fails the restore: the transcript and the changes always come
  back.
  The note also names the rebuildable directories left out, to install or build again.
- **Incremental checkpoints** (until the addendum of 2026-12-12; since then a checkpoint holds none of the session's
  work and its size is that of the conversation).
  With the reference a checkpoint is incremental against git: its size
  is the size of the session's own work, not of the repository.
  Deltas between two checkpoints are not adopted: each checkpoint is sealed
  under a key of its own (ADR-072 §3), the hub cannot share chunks without learning which parts of two workspaces are
  equal, and a chain of deltas would have to be kept whole until the next full checkpoint.
- **How many.**
  `AGENT_HUB_CONTEXT_KEEP` is **1** per task since part 2 (the owner's rule of 1 December: only what a
  continuation needs is kept, and it needs the newest checkpoint; part 1 kept 3 as a fallback).
  Since E-66 (section 7)
  this is the number a reader sees: the older checkpoints move into the archive `hub.context_object_removed` /
  `hub.context_chunk_removed` instead of being deleted; "pruned" and "deleted" below mean this move.
  Since [ADR-3022](3022-what-the-hub-stops-keeping.md) the archive keeps a chunk 72 hours after its move, then it is deleted.
  A newest checkpoint
  that does not restore takes the documented emergency path (`context_missing`, ADR-072 §7), as before when all three
  failed; the runner's local cache keeps the previous one on the device that took it.
  A checkpoint the hub pinned for a
  successor after a device failure (`session.restore_object`, ADR-087 §3) is never pruned before that successor has completed one of its
  own.
- **Closed tasks.**
  A closed task is not continued unless someone reopens it with a prompt.
  Its checkpoints leave the
  live tables (since E-66: move into the archive, section 7) `AGENT_HUB_CONTEXT_CLOSED_DAYS` (default **30**) days
  after closing (job `storage.context_retention`, hourly, one
  object per transaction; the delete repeats the condition in the same statement, so a task reopened meanwhile keeps
  them).
  Reason: a follow-up of a closed task - a review comment, a failed release - comes within
  days; four weeks cover a review cycle and a release with margin, and with the reference the checkpoints of that
  window are small.
  **Reopening**: a prompt to a closed task within the window continues the original conversation as
  before (ADR-072 §1); after it the new main session takes the documented path `context_missing` - it reads the task's
  messages, and its repositories are where the task left them on GitHub (branch, pull request).
  Idle and failed tasks
  keep their checkpoints: they are not ended ("Retry" and the next prompt continue them).
- **One-time cleanup (until E-66).**
  `agent-hub storage-cleanup` applied the rules once to the stored backlog, beside
  the running hub, as its writer role, one object per transaction with a pause between batches, and printed the size of
  the database and of every table before and after.
  Since E-66 (section 7) its phases for checkpoints, receipts and
  samples, its option for the closed days and the keep and closed-days fields of its settings are gone: the jobs move
  such rows into the archives, which frees no disk, so a one-time run would gain nothing.
  Only the phases `terminal`
  and `browser` (section 2) remain; its settings are the batch and the pause.
- **Giving the space back.**
  `agent-hub storage-reclaim` runs `VACUUM (FULL, ANALYZE)` table by table as the owner,
  each statement with a `lock_timeout` (default 5 s; a busy table is skipped and reported).
  Chosen over `pg_repack`:
  after the cleanup the checkpoint tables hold little, so the exclusive lock lasts about a minute per GB that remains,
  while `pg_repack` needs a server extension installed by a superuser and a client of the server's exact version.
  `--plain` (`VACUUM` without `FULL`) takes no exclusive lock and needs no extra disk; the space is then reused by the
  table instead of given back.
- **The event table without the long lock.**
  `hub.event` holds tens of GB, so its `VACUUM FULL` would stop the hub for most of an hour.
  `agent-hub storage-swap` writes the fresh copy beside the running hub, compares every row and exchanges the two tables with a short lock ([runbook](../runbooks/hub-storage.md) section 4).
  Events that the retention `hub.prune_events_onward` removes up to one place ([ADR-3022](3022-what-the-hub-stops-keeping.md)) are not copied but booked in `hub.event_pruned`, so no space is left to reclaim again.
  The exchange moves the retention's place `hub.event_expiry_cursor` there in the same transaction, after it has checked that everything the rules name before it is gone; a database without that place loses nothing by the copy.
  The exchange asks for its exclusive lock at once and never reaches it over a weaker one: PostgreSQL would end an append that had read the table before (`deadlock detected`).
  A vacuum of the table is awaited with the finished copy kept, and never ended, because ending it would only make it start again on a table that needs it.
  The copy writes at most 16 MB per second into the server's log, because an unlimited one makes the hub's own commits wait for the disk.
  The old table is compared with the new one before it is dropped, because that step cannot be undone.
  It needs no server extension, because the rows of `hub.event` are never updated: a trigger that notes the keys of appended and deleted rows is enough to keep the copy complete.
  The exchange moves both tables between schemas, so the names of the table, its indexes, its constraints and its triggers stay.
  It waits for snapshots older than the copy, because a `REPEATABLE READ` transaction would miss rows in the new table.

### 2. No terminal recording is kept (part 2, rule E-46)
The owner's rule of 1 December: *what is a copy, derivable or only passing through is not kept.*
The
`session.terminal` events are the screen bytes of a session.
What the session did is kept already, in a form a person
reads: the conversation (`session.output`), the facts of every tool call (`session.tool`, no result text) and the file
changes as path, operation, size and digest (`session.file`), both since the owner's decision of 2026-12-12.
The
recording is a second copy of the same work - 3.4 million events and 3.9 GB of the 6.4 GB event
table, against 10 MB for all conversations.
Rule E-46 (merged with #349): no terminal recording is kept, and the stored
ones are deleted completely (on 1 December the production hub held about 4.35 million of them, about 8 GB with their
indexes).
Since E-46 (#357) the guest records nothing, the runner forwards nothing and the hub refuses the kind
(`kind_not_allowed`), so nothing new arrives.
An earlier draft of this part kept a window while the session lived; E-46
replaces it, and no job keeps deleting: the operator removes **every** stored `session.terminal` event, of live and
ended sessions alike, with one run of `agent-hub storage-cleanup --apply --class terminal` after the deployment
(`agent_hub.storage.terminal`: session by session, then whatever has no session the hub knows).
Note of 2026-12-14 (#1127): `--phase terminal` is the former name of that run; without `--apply` it now only counts.
The run removes them through `hub.prune_terminal` (hub migration 0051), the only way out of the append-only event
table: a `SECURITY DEFINER` function that deletes only `session.terminal` rows and adds count, XOR of the `scope_seq`
and bytes of what it removed to `hub.event_pruned`.
An earlier draft also required the audit job's cover (ADR-063 §4);
since E-46 the job no longer summarises the kind, so that condition protected nothing and could keep an event above the
cover for ever - it is gone, and every stored terminal event is deletable.
The trigger `hub.refuse_change` lets exactly
that delete through; every other change of an append-only row is refused as before.
Every kept event keeps its
signature.
The org export carries `event_pruned`, and the restore checks that the kept events of a scope and the
pruned count make up its head and that the XORs match (`agent_hub.backup.restore.verify_events`): no other event can be
missing unnoticed.
The web treats a seq a pull does not return as an event it does not read
(`web/src/core/net/sse.ts`), the runner's pull never asks for terminal output.

The pictures of the platform browser.
Until 2026-12-12 a `browser.action` event carried the JPEG of the page after
the action (ADR-085).
Since the owner's decision of that day (ADR-085 amendment: the hub stores no pictures) the
runner writes the entry as text only, so no new picture arrives.
`hub.prune_browser` (migration 0051) removes such
events the same way and into the same account, and `agent-hub storage-cleanup --apply --class browser-pictures` runs
it; no default run includes that class and no job calls it.
Note of 2026-12-14 (#1127): `--phase browser` is the former name of that run; without `--apply` it now only counts.
The hub cannot tell a sealed entry with a picture from one without, so the
class removes every stored entry, the text record included.
Done on production: on 2026-12-12 the phase removed all
19,155 stored `browser.action` events (1.13 GB) from the production hub; for DEV and STG no run is recorded.
Still
stored: the pictures of the checks for humans in the `verify` responses written before that day (sealed rows of
`hub.device_response`, not cleaned, E-66; ADR-100 amendment of 2026-12-12) and the pictures inside the session
context checkpoints stored before it (ADR-072 addendum).

Under E-66 the removal of `session.terminal` events and the removal of `browser.action` events are a recorded
exception, not changed by section 7: E-46 orders the deletion of recordings, E-66 forbids the hub to delete.
The owner
decides between the two ([KONZEPT, Offene Abweichungen](../KONZEPT.md#d-offen)); until then both phases stay as
described here.

### 3. No full copies of outputs; passing-through rows leave the live tables (part 2)
Since E-66 (section 7) every "go", "pruned" and "retention" of this section means a move into the table's archive
`hub.<table>_removed`; nothing is deleted.
Since [ADR-3022](3022-what-the-hub-stops-keeping.md) the archived context chunks go after 72 hours, and work VMs write no `workvm.run` at all.
- **Tool calls and file changes**: the runner caps a tool's `input`, `result_summary` and `input_summary` at 8192
  characters (`agent_runner.sessions.clip.cap`, marked); since the owner's decision of 2026-12-12 a `session.file`
  holds no patch ([ADR-025](025-interactive-tui-with-gateway-metrics.md) addendum 2026-12-12).
  The full content stays in the session's
  transcript, its workspace and git.
  **`workvm.run`** kept the first 2048 and the last characters of a job's output
  (8192 in all) until the addendum of 2026-12-12, since which it keeps none of it (only its size); a longer output was captured whole as the run's log object (ADR-080) until then - since the
  addendum "no copies of code" below no log is stored, and the logs stored before go 30 days after their task closed (part 2).
  Stored events are sealed: the hub cannot shorten what is already stored (434 MB of `session.tool`, 160 MB of
  `session.file`, 63 MB of `workvm.run` on 1 December; 6.5 GB and 311 MB on 12 December), and under E-66 it deletes
  none of them; the caps and the reduction act on everything new.
  Changed by the owner's decision of 2026-12-15 (addendum 2026-12-15 on event contents, below): the stored tool,
  operation result, run and file events of before 2026-12-14 above 8192 sealed bytes go by hand through the class
  `event-contents-2026-12`, each leaving a placeholder.
- **Checkpoints**: `AGENT_HUB_CONTEXT_KEEP` 1 (section 1).
- **Outbox receipts**: a receipt only answers a resend of its item, and a device resends only what it has not seen
  acknowledged (`device_stream.last_origin_seq`).
  Receipts below that position go an hour after they were stored (7
  days before), every 10 minutes in batches; a resend of a pruned item is answered `replayed` as before (ADR-030).
- **Raw metric samples**: 7 hours (48 before); the 5-minute rollups stay 90 days.
  The charts of 6 hours and less read
  the raw samples, 24 hours and more the rollups.
  The hour above the longest raw chart is a margin: the web's window
  ends up to a step after the browser's clock and reaches the hub later, and the hub checks the start against its own
  clock (a retention of exactly 6 hours refused such a request with `400 /step`).

### 4. The lock against relapse (part 2)
- **Every table has a named bound** (`agent_hub.storage.bounds.BOUNDS`: `retention`, `latest`, `entity` or `record`
  with its rule).
  `tests/platform/hub/storage/test_bounds.py` fails for a table of the migrated schema without an
  entry, and for a table that grows with time (`event`, the checkpoint tables, receipts, samples, rollups) without a
  `retention`: a new table cannot be merged without its rule.
  Since E-66 `retention` bounds what readers load (the
  live table), not what is stored; `agent_hub.storage.history` names for every table how what the hub removes or
  overwrites is kept (section 7), and its guard test fails for a table without an entry.
- **Database size per active task**: the job `storage.textfile` writes `agent_hub.prom` every minute into
  `AGENT_HUB_TEXTFILE_DIR` (the hub host's node_exporter textfile directory, like the runner's file) with the database
  and table sizes, the active (not closed) tasks and `agent_hub_database_bytes_per_active_task`.
  The alert rule
  `agent-hub-database-per-task` fires when that stays above 50 MiB for 30 minutes.
- **The measured test** `tests/platform/hub/storage/test_measured_sizes.py` fills a hub like the production hub of
  1 December at 1/100 and asserts what the cleanup and the reclaim leave.

### 5. The audit of reads (part 2, a review without a change)
Every authenticated read writes `read.<resource>` before its answer leaves the hub (03-api.md §1, [KONZEPT §8 Punkt 6](../KONZEPT.md#k-8-b6)
"Lesezugriffe protokolliert"), and ADR-063 §3 already counts the repeats of one read key within 300 s in one
`audit.repeat` row.
A summary per reader and hour would drop which pages and filters were read within the hour - the
query fingerprint is part of the read key on purpose (ADR-063 §3) - and would need a new decision against P6; the
chain is never shortened (ADR-063).
The one exception is ADR-063 §6 (the owner's decision of 2026-12-15): the production hub removes the rows of
`read.device.pull`, `read.session.get_operation` and `read.session.get_subagent_result` from before their fixes once,
and proves the chain from a signed anchor on.
(Since the addendum of 2026-12-14 to ADR-063 §3 the position of a polled feed - `cursor` and `after` of the three
feed routes - is left out of that fingerprint: it names no filter, only where the reader stands; `before`, which pages
back through history, stays in it.)
The audit table (224 MB, 300 000 rows) is the hub's record and stays; nothing is
changed.
Its growth is one row per distinct read in five minutes, not per request.
Update (ADR-063 §3, amendment of 2027-01-01): the repeats of an answered read are counted per hour, so its growth is one row per distinct answered read in an hour and one count.
The query fingerprint stays part of the read key, so which pages and filters were read stays visible.

### 6. Measured (part 2)
Measured before E-66: since section 7 `test_measured_sizes` applies only the class `terminal` (formerly the phase `terminal`) and asserts that the
checkpoints, receipts and samples stay as they are; the figures below are those of part 2.
`test_measured_sizes` at 1/100 of the production hub of 1 December, sizes after `VACUUM FULL` before and after the
cleanup of that time (closed days 1): `context_chunk` 102.6 → 13.8 MB, `event` 74.4 → 18.2 MB, `outbox_receipt` 6.3 → 0.08 MB,
`metric_sample` 4.3 → 0.6 MB; together 187.6 → 32.8 MB.
What remains: one checkpoint per open task, still the full
archive of before part 1 until the task takes its next (reduced) checkpoint; the sealed tool, file and run events
already stored (no terminal event remains, rule E-46).
At full size that is about 3.3 GB right after the cleanup, plus
the audit (224 MB), going down as the open tasks take new checkpoints; growth from then on is the tasks' own work.

### 7. The hub does not delete (E-66, 2026-12-08)
The owner's general rule of 7 December ([E-66](../KONZEPT.md#e-66)), implemented on 8 December, replaces the rule of
1 December (*what is a copy, derivable or only passing through is not kept*) for the data the hub receives.
Since 2027-01-01 the rule says expressly that it binds the software's own deletions and that people may delete.
This section describes what is built, which also keeps a copy of what a person deletes; that is an open deviation ([KONZEPT, Offene Abweichungen](../KONZEPT.md#d-offen)).

- **Bounds are on what readers load, not on what is stored.**
  The live tables keep their rows, columns, indexes and
  readers, and the retention jobs of sections 1 and 3 stay, as **move** jobs: a row that leaves `context_object`,
  `context_chunk`, `attachment_object`, `attachment_chunk`, `outbox_receipt`, `metric_sample`, `metric_rollup` or
  `request_nonce` is moved into its typed archive twin `hub.<table>_removed` (migration `20261210092541_removed_archives`).
  No API reads an archive.
- **Every other delete or overwrite is kept by a trigger.**
  `hub.keep_row()` copies the old row into the append-only
  table `hub.row_history` before a delete or update of a kept table loses it (migration `20261210092540_row_history`), also for
  older hub code during a rollout and for `ON DELETE CASCADE` children.
  An update writes a row only when a kept column
  changed; an optional seventh trigger argument names bump columns, a time the writer sets anew with every write, whose
  change alone keeps nothing (migration `20261212095639_row_history_bumps`, task 01a2699c: only
  `dfx_issuer.announced_at` and `personal_rules_use.set_at`).
  Where such a time carries information it is no bump
  column: `vm.state_at` (when a VM entered its state), and `set_at` of `subscription_use` and `mailbox_use` (no insert
  is kept, so the first update's version keeps when a release began) - their writers update the row only when a value
  other than `set_at` changed (`set_use`), so a mirror sent again with the same value writes nothing.
  A removed passkey, credential, agent or link
  stays unusable; only its data stays.
  Secret columns are never copied.
  The triggers are named `<table>_history` and
  `<table>_removed`; their functions run `SECURITY DEFINER`, and the writer holds only `SELECT` on the keep tables, so
  the hub code cannot write or forge a kept row (`02-data-model.md` §2.10).
- **The list.**
  `agent_hub.storage.history` names every hub table as kept (`HISTORY` or archive) or exempt with its
  reason; a guard test enforces it.
  The exempt places (secret material, the content of deleted community messages,
  the recordings of section 2, data derived at run time or held elsewhere, and past migrations) are listed with their
  reasons in [KONZEPT, Offene Abweichungen](../KONZEPT.md#d-offen).
- **No disk is freed.**
  `agent-hub storage-cleanup` keeps only the phases `terminal` and `browser`; `storage-reclaim`
  gives back only what those and `VACUUM` free.
  Later decisions of the owner added classes that delete by hand: those of 2026-12-14 for rows of the archives, and those of 2026-12-15 also for live checkpoints above 32 MiB sealed before 2026-12-11 and logs taken before 2026-12-13, both of tasks no session works on (addenda 2026-12-14 and 2026-12-15 below).

**Growth.**
Without deletion the database grows.
Figures from this repository: the database grew from 11 to 14 GB
in 3 h 40 min on 30 November (about 0.8 GB/h at the checkpoint sizes of that day; data disk 95 % full; section
"Context"); the measurement of 1 December (`tests/platform/hub/storage/test_measured_sizes.py`): `context_chunk`
9.8 GB in 5200 chunks, `event` 6.4 GB, `outbox_receipt` 683 MB for 3.6 million rows of 7 days, `metric_sample` 484 MB
for 1.15 million rows of 48 hours; quota readings every 15 minutes (`agent_hub/subscriptions/history.py`), device
samples every 15 s ([08-monitoring.md](../spec/08-monitoring.md)).
Expected growth per day of what is now kept
(rows a day = cadence × count; bytes = rows × the row size):

- Table (what writes): `outbox_receipt_removed`
  - Rows per day: about 514 000
  - Bytes per day: about 98 MB
  - Basis: 3.6 million rows / 683 MB in the 7 days the receipts were kept on 1 December (`test_measured_sizes.py`; section 3)
- Table (what writes): `metric_sample_removed`
  - Rows per day: about 575 000
  - Bytes per day: about 242 MB, up to about 259 MB
  - Basis: 1.15 million rows / 484 MB in the 48 h the samples were kept on 1 December (same; 420 B a row); the CPU health of `20261210090918_cpu_health` adds at most about 30 B a row (four `real`, one `bigint`, `cpu_probe`; NULL for devices and sessions), at most about 17 MB a day
- Table (what writes): `metric_rollup_removed`, from day 90
  - Rows per day: about 28 800
  - Bytes per day: about 12 MB, up to about 16 MB
  - Basis: 575 000 samples a day / 5 760 samples per entity a day (one per 15 s, `agent_runner/metrics/tasks.py:30`) = about 100 entities × 288 five-minute buckets; 420 B a row like a sample (a rollup has as many columns); `20261210090918_cpu_health` adds 24 columns of the CPU health and the memory inside a VM (16 `real`, 8 `bigint`), at most 128 B a row, about 3.7 MB a day
- Table (what writes): `context_object_removed`, `context_chunk_removed`
  - Rows per day: –
  - Bytes per day: unknown; at most about 19 GB
  - Basis: 0.8 GB/h × 24 h at the full checkpoints of 30 November (section "Context"); checkpoints are smaller since section 1, and the repository has no figure for them since - the main risk, measured before the rollout.
    Cadence: one checkpoint per main session at each end of a turn (`idle`, and at `suspended`, `stopped`, `failed` and before its VM goes away) and one per `CONTEXT_INTERVAL_SECONDS` (600) of work within a turn, counted from the turn's start, the guest's `prompt_accepted` (`agent_runner/contexts/session_state.py`, `store.working_since`); an unchanged conversation is not stored again.
    Only the `prompt_accepted` that opens a turn starts that count; a prompt typed into an open turn moves nothing (`runner.context_session.turn_ended`).
    Before 2026-12-14 the interval counted from the last checkpoint, so a session idle longer than 600 s got a periodic checkpoint seconds into its next turn and a second one at its end (16 of 33 gaps of one session 15-64 s on 2026-12-13)
- Table (what writes): `request_nonce_removed`
  - Rows per day: one per signed request
  - Bytes per day: about 0.2 KB per signed request, kept for ever and exported with the owner of its key
  - Basis: every signed request inserts one nonce (`agent_hub/auth/gate.py:146` → `agent_hub/http/nonces.py:26-35`), which moves to the archive 600 s later;
    row from the column list: tuple header 24 B, `removed_seq` 8, `removed_at` 8, `seen_at` 8, `key_id` (`session.` and 32 hex, about 41 B), `nonce` (about 23 B) plus the primary key and the `(owner_kind, owner_id)` index plus `owner_kind`/`owner_id`, about 0.2 KB.
    The repository has no count of signed requests: the audit (300 000 rows, 224 MB, section 5) is no proxy, because it writes one `read.<resource>` row per distinct read in 300 s (since ADR-063 §3, amendment of 2027-01-01: per hour when it was answered) and none for most writes of a device
- Table (what writes): `row_history`: `usage_counter` (`context_used_tokens` and the other latest values)
  - Rows per day: at most 8 640 per session that makes requests all day
  - Bytes per day: at most 2.9 MB per such session
  - Basis: one `usage` item per session at most every 10 s (`agent_runner/model/merge.py:53`, `WINDOW_S`), each an UPSERT that sets the latest values (`agent_hub/usage/outbox.py:82`, `UPSERT_COUNTER`); 0.33 KB a row
- Table (what writes): `row_history`: `device.capacity`
  - Rows per day: at most 5 760 per device
  - Bytes per day: at most 2.9 MB per device
  - Basis: a heartbeat every 15 s (`agent_hub/scheduler/jobs.py:6`, 03-api.md §6.2) writes the capacity only when it changed (`agent_hub/stream/presence.py:160-163`); 0.5 KB a row (the capacity object of about ten counters)
- Table (what writes): `row_history`: `device_vm_queue`
  - Rows per day: at most 5 760 per device
  - Bytes per day: at most about 115 MB per device whose full queue changes at every sample; 0 while it is empty or unchanged
  - Basis: one device sample every 15 s (`agent_runner/metrics/tasks.py:30`) replaces the queue, a row only when `counts` or `entries` changed; up to 100 entries of about 0.2 KB (kind, task, size, since, reason), about 20 KB a row before TOAST compression.
    Note (task 01a2699c): runners before that task derived each `since` anew at every sample from two clocks, a few milliseconds off each time, so every non-empty queue counted as changed and reached the upper bound;
    the hub now keeps the stored entries when only `since` moved by less than 1 s (`agent_hub.outbox.handlers_metrics.steady_entries`), which absorbs that jitter, and the runner reports a wall time stored once per request
- Table (what writes): `row_history`: session placement
  - Rows per day: 1 per placement, plus 1 per wait, retry or move, plus 1 per release request, answer or clearing of a capacity move and 1 per change of a task's move marks
  - Rows per day for the state reason: 1 more per change of a session's `state_reason`, only when the same update would not already write a row for another watched column; otherwise that one row holds the old reason as well
  - Bytes per day: about 0.4 KB per placement
  - Basis: the watched placement and release columns of `session` (`agent_hub.storage.history.SESSION_PLACEMENT`, `SESSION_RELEASE`) and `moved_at`, `move_after_turn` of `task`
  - Basis for the state reason: the watched column `state_reason` of `session` (`agent_hub.storage.history.SESSION_REASON`)
- Table (what writes): `row_history`: quota readings
  - Rows per day: at most 96 per window of a primary record (`five_hour`, `seven_day`, `weekly:<model>`) and per further subscription (until 2026-12-27 also per platform device with token files)
  - Bytes per day: about 34 KB per window, 58 KB per further subscription
  - Basis: a reading every 900 s (`agent_runner/quota/subscription.py:79`), a row only when a watched value changed; 0.35 KB (one window), 0.6 KB (the windows of a subscription)
- Table (what writes): `row_history`: `subscription_sample`, `operator_sample`, from day 90
  - Rows per day: 96 per subscription (at most 288); `operator_sample` gets no new sample since 2026-12-27 and its last ones leave the live table 90 days later
  - Bytes per day: about 86 KB per subscription (at most 0.26 MB)
  - Basis: one sample per reading (900 s) in a 300 s bucket (`agent_hub/subscriptions/history.py:18-20`, `:65`), leaving the live table after 90 days; 0.9 KB a row (reading, state, `fable_state`)
- Table (what writes): `row_history`: every other table
  - Rows per day: one per change a person or device makes (sign-in, record, link, setting, mute)
  - Bytes per day: small against the rows above
  - Basis: one row per change

Row sizes of `row_history` follow from its column list (`02-data-model.md` §2.10): about 210 B in the table (tuple
header 24 B, `id` 16, `sel_id` 16, `changed_at` 8, `xact` 8, the short texts, `row_key` as jsonb about 50-60 B) and
about 120 B in its three indexes, plus the jsonb of the changed values (about 45 B for one number, more for objects).
The repository names no count of signed requests, working sessions, devices, owners or subscriptions of the production hub: the
operator multiplies the figures per unit by the counts of the deployment.
Together without the checkpoints: about
352 MB a day, up to about 373 MB with the CPU health (receipts, samples, from day 90 rollups) plus per working session up to 2.9 MB, per device up to
2.9 MB (and up to 115 MB with a busy start queue), per further subscription about 0.06 MB and per primary record
about 0.03 MB per window (0.1 MB with three windows), from day 90 another 0.09 MB per subscription.

**Rollout.**
Before deploying, the operator measures the daily sum of the sizes in `session.context_saved` of the
audit, the counts the table needs (working sessions, devices, subscriptions) and the free disk of the hub, and sizes the
data disk for the expected growth ([runbooks/hub-storage.md](../runbooks/hub-storage.md) §6).
During the rollout the
export of the previous hub code refuses to run against the new schema (its rules do not know the new tables) until the
new code runs - as with every new table; take the export before the migration or after the new code is up.
A restore
from several export files keeps only the newest version of a row in its merge (`agent_hub.backup.restore.merged_sql`);
the older versions travel inside the export as `row_history`.

## Consequences
- Since E-66 (section 7) nothing of the consequences below frees disk except the phases `terminal` and `browser`;
  "gives back" and "go" mean that the rows leave the live tables for their archive.
  The classes of the owner's decisions of 2026-12-14 and 2026-12-15 (addenda below) free disk too, after `storage-reclaim`.
- The checkpoint tables stop growing with the size of the repositories; they grow with the work done in the sessions
  and give the checkpoints of closed tasks back after 30 days.
  Existing full checkpoints are replaced by small ones as
  the tasks go on (one per task since part 2) or go with the cleanup.
- No terminal recording is available any more (E-46); the session's conversation and tool calls are.
  The deletion
  cannot be undone except from a backup taken before it.
  New hub migration 0051 (`hub.event_pruned`, `hub.prune_terminal`); new setting
  `AGENT_HUB_TEXTFILE_DIR`; new alert rule `agent-hub-database-per-task`.
- A restore on another device depends on a checkout by the session for the committed files; on the device that took the
  checkpoint nothing changes for the session.
  The runner keeps encrypted copies of those files, bounded like its cache.
- New setting `AGENT_HUB_CONTEXT_CLOSED_DAYS`; new runner table `runner.git_tree` (migration 0043); new member
  `git.json` of the context archive (an older runner refuses such an archive at a restore and takes the reported
  emergency path, `context_invalid`, ADR-072 §7: runners are updated together).

## Addendum (2026-12-07): the disk ran full
On 7 December the data disk of the hub (100 GiB) ran full and PostgreSQL stopped.
Almost all of it was
`hub.context_chunk`: 55 GB with its TOAST table for 35 GB of live checkpoints.
New checkpoint bytes went from below
1 GB a day (24 to 30 November) to 7.9 GB on 3 December and 11 GB by 14:00 UTC on 7 December; 651 closed tasks held
24 GB, and single checkpoints reached 1.3 GB.
The measures below bound what the hub receives and watch its disk; none
of them makes the hub delete anything it does not delete today ([KONZEPT E-66](../KONZEPT.md#e-66), the same day: the
hub does not delete).
A shorter retention of closed tasks (7 instead of 30 days) and removing a refused upload at the
refusal instead of after 6 hours were proposed and are left out: both would delete more, and E-66 leaves the
existing deletion points to the owner ([Offene Abweichungen](../KONZEPT.md#d-offen)).

1. **Retention of closed tasks: unchanged.**
   `AGENT_HUB_CONTEXT_CLOSED_DAYS` keeps its default of 30 days (section 1).
2. **A refused checkpoint stays on its device** (an open deviation from [E-78](../KONZEPT.md#e-78), no permission).
   `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES` bounds one checkpoint (32 MiB
   since the addendum of 2026-12-08 below; 500 MiB was proposed here first).
   A chunk that declares the object's `size`
   above it is refused at the first chunk, before anything of the object is stored (addendum "a refused checkpoint
   stores nothing" below; a runner declares it to a hub whose device state names `contexts`).
   A chunk without `size`
   (an older runner, or a hub without that section) is refused only when it would cross the limit
   (`413 quota_exceeded`, `detail.quota {scope: "object", limit, used}`), and what that upload stored before goes, as
   for every interrupted upload, after 6 hours without a chunk (`contexts.expire`).
   Either refusal writes the audit row
   `session.context_refused`.
   The runner ends the object `refused` (log line `upload_refused`; the session's
   checkpoint is not saved at the hub, the device keeps its local copy) and keeps the limit for that session, so its
   later checkpoint above it is not sent at all (`upload_skipped`, `ContextEnv.object_limits`; addendum 2026-12-08
   below, point B).
3. **No Git bundles in a checkpoint.**
   The cause of the jump since 3 December matches in time the A38 flow in which
   sessions fetch `github.bundle` (HOT-58; ADR-552 and ADR-655 of 3 and 4 December): the bundle lies in
   `bundles/<owner>/<name>/git.bundle` of the workspace, outside every repository directory, so the reduction of
   section 1 kept it in every checkpoint.
   Point C of the addendum of 2026-12-08 below leaves it out.
4. **The data volume is watched.**
   `AGENT_HUB_DATA_VOLUME_DIR` names a directory on the database's file system (a
   read-only mount in the hub's container suffices); the job `storage.textfile` writes its size, free bytes and used
   ratio into `agent_hub.prom`.
   Rules `agent-hub-data-volume-warning` (above 80 % for 10 minutes) and
   `agent-hub-data-volume-critical` (above 90 % for 5 minutes).
5. **The dead space of the checkpoint table** is handled by the addendum of 2026-12-08 below (its hub migration
   vacuums after fixed dead-row thresholds); this addendum adds no storage parameter of its own.

Unchanged: one checkpoint per task (`AGENT_HUB_CONTEXT_KEEP` 1), deleted in the commit of its successor; idle and
failed tasks keep theirs.

## Addendum of 2026-12-08: why the bounds did not hold, and the dead space

**Measured** on the production hub on 2026-12-08 (read-only; database 99 GB, 39 GB on 2026-12-04, 11 GB on
2026-11-30): `hub.context_chunk` 78 GB, of which 77 GB TOAST, while its live chunks hold 43 GB (`sum(pg_column_size)`)
and `hub.context_object` sums to 43.3 GB - 962 complete checkpoints (42.2 GB) and 21 450 complete logs (1.1 GB).
TOAST
statistics (`pg_stat_all_tables`, PostgreSQL's running estimates): about 13.1 million live and 1.7 million dead rows,
32 autovacuum runs.
`hub.event` 14 GB (6.6 GB TOAST, no dead
rows), `hub.audit` 4.5 GB, `hub.outbox_receipt` 0.9 GB.
The live checkpoints by task state: closed 28.1 GB (766
tasks; 26 GB of them closed within the last 7 days), idle 9.1 GB (133), starting 2.7 GB (22), working 2.3 GB (38),
failed 0.2 GB (3) - each rounded by `pg_size_pretty`, so their sum (42.4 GB) differs from the exact 42.2 GB.
The
largest single checkpoints are 1.6, 1.3 and 0.5 GB; one task committed a 1.35 GB checkpoint
every ten minutes while it worked (audit `session.context_saved`, 2026-12-05).

**Why the bounds of this ADR did not hold.**
The rule "one checkpoint per task" holds (only tasks with a pinned
predecessor hold two).
Two things grow beside it:

1. *Dead space.*
   Every save writes the whole archive again and the commit deletes the one it supersedes, so the table
   turns over gigabytes per hour while a few large tasks work.
   The server's autovacuum vacuums a table only after
   `autovacuum_vacuum_scale_factor` (0.2) of its rows are dead - for 13 million TOAST rows about 2.6 million rows, 5 GB
   - so the file grows to the high-water mark of live plus not yet vacuumed chunks and never shrinks: 35 GB of the
     78 GB are free or dead space.
2. *Closed tasks.*
   The window of section 1 is filling: HOT-37 removed the backlog at the start of December, and since
   then every closed task keeps its checkpoint for 30 days.
   About 90 tasks close per day (617 in the last 7 days) at
   about 42 MB each (some several hundred MB): 3.7 GB a day, 28 of the 42 GB of live checkpoints after a week.
   With
   the window full the closed tasks alone would hold about 110 GB.

**The fix of this addendum: the dead space.**
Migration `0107_context_chunk_autovacuum` vacuums `hub.context_chunk`
after 100 dead rows and its TOAST table after 100 000 dead rows (about 200 MB; a TOAST row holds about 2 KB, a chunk
row 2 MiB) instead of a fifth of the table.
Such a vacuum makes the space reusable only when it also cleans the TOAST
index, and PostgreSQL skips that cleanup while dead rows sit on less than about 2 % of the TOAST pages (the index-scan
bypass; measured in Review 2 on PostgreSQL 16 with chunks of this shape: the file grew until about 2.5 % of its pages
were dead, then stayed).
So the file stays within about 2-2.5 % above the live chunks plus the checkpoint being
written (up to 1.6 GB), instead of the 45 % measured.
Forcing the cleanup (`vacuum_index_cleanup = on`) would remove
that slack but scan the whole TOAST index on every run, every few minutes under heavy turnover; the slack is cheaper.
The change keeps every rule of what is kept and deletes nothing: it only lets PostgreSQL reuse the space of rows that
are gone already.

**What the hub keeps is not changed here (E-66).**
Rule [E-66](../KONZEPT.md#e-66) of 2026-12-07 - the hub does not
delete what it receives and what is informative or useful - names the retention rules of this ADR as an open deviation
that the owner decides.
So this addendum keeps every rule of sections 1 and 3 as it is (one checkpoint per task, 30
days for a closed task, `AGENT_HUB_LOG_KEEP`, 6 hours for an abandoned upload) and shortens or lengthens none.
The
measured choices put to the owner; asked the same day whether the hub should delete a closed task's checkpoints
sooner, the owner answered „wir löschen nichts!“ (next addendum), so the 30 days stay:

- Closed tasks keep their checkpoints: 2 days
  - Live checkpoints in steady state: about 22 GB (open 14.3 + closed 7.4, i.e. 3.7 GB a day for 2 days + logs 0.6: 0.4 of open tasks measured, about 0.15 of tasks closed within 2 days, from 0.49 GB in 7 days)
  - Note: the device that ran a task keeps its newest checkpoint in its cache (`agent_runner.contexts.checkpoint`, "Cache"), so a reopening there still restores; elsewhere `context_missing`
- Closed tasks keep their checkpoints: 30 days (today)
  - Live checkpoints in steady state: about 125 GB (open 14.3 + closed 110 + logs)
  - Note: reached about four weeks after HOT-37
- Closed tasks keep their checkpoints: for ever (E-66 without exception)
  - Live checkpoints in steady state: grows by about 3.7 GB a day, about 1.35 TB a year
  - Note: nothing of a closed task is lost

**Expected size with this change.**
Live checkpoints 43 GB today, growing towards the steady state of the chosen
rule; the file stays within about 2.5 % above them plus the checkpoint being written - about 1 GB plus up to 1.6 GB
at today's size, about 3 GB plus that at 125 GB - instead of 35 GB.
After the one-time reclaim the table holds about
45 GB instead of 78 GB, the database about 66 GB instead of 99 GB (14 GB events, 4.5 GB audit, about 2 GB the rest).

**Rollout.** (1) Deploy the hub: `agent-hub migrate` applies `0107_context_chunk_autovacuum` (storage parameters only,
a `SHARE UPDATE EXCLUSIVE` lock for the moment of the change, no rewrite); from then on the table stops growing beyond
its live content and the slack above. (2) Give the 35 GB back once: `agent-hub storage-reclaim --table context_chunk` as the owner
(runbook hub-storage, section 4).
`VACUUM FULL` copies the live chunks (about 43 GB) into a new file, so the disk
needs that much free room, and holds the table's `ACCESS EXCLUSIVE` lock for about a minute per GB - 40 to 45
minutes.
Every read and write of a chunk waits that long: uploads, but also the downloads of a restore, and each
waiting request holds a connection of the hub's pool, so a few of them can stall the whole hub.
Run it in a
maintenance window with the hub stopped (its runners retry uploads afterwards).
Without that window or that room use
`--plain`: no exclusive lock, the space is reused instead of given back.
`pg_repack` (rejected in section 1 because
the tables were small after the cleanup) would avoid the pause; it stays out for the reasons named there.
No
`storage-cleanup` is needed for this change.

**Not changed here.**
`hub.event` (14 GB): which kinds fill its 6.6 GB of TOAST is not measured yet (a full scan of
the table); `--phase browser` (section 2) ran on production on 2026-12-12 and removed the browser's record (19,155
events, 1.13 GB).
The size of single checkpoints (up
to 1.6 GB, mostly Claude Code's `file-history`) is bounded by the next addendum (no `file-history`, at most 32 MiB per
checkpoint); with it the checkpoint being written adds at most 32 MiB to the slack above, and the closed tasks' share
grows more slowly than the 3.7 GB a day measured here.

## Addendum 2026-12-08: a checkpoint holds no copies of files (rule E-67)
**Measured cause** (production hub, 2026-12-08): context checkpoints were 78 of the 99 GB of the hub database.
The
largest checkpoint (1585 MiB) was 95 % Claude Code's `file-history/<id>/` (1.5 GB: 732 copies of files, one before
each edit).
The checkpoints of closed tasks were 30 GB, kept 30 days by section 1; the object limit was 8 GiB, so
nothing stopped such a checkpoint.
The owner's rule ([E-67](../KONZEPT.md#e-67)): the hub stores what it needs for
its work, and nothing twice - what GitHub holds or the database holds already is not stored again.
Asked on 2026-12-08
whether the hub should delete a closed task's checkpoints at once, the owner answered: „wir löschen nichts!“
This
addendum therefore deletes nothing and changes no existing deletion: rule [E-66](../KONZEPT.md#e-66) holds, and the
retention of section 1 (30 days after the close, the logs with them) stays as it is, an open deviation of E-66.
It only
stops the hub from storing what it does not need.
Two changes:

- **A. The guest no longer exports `file-history`.**
  `agent_guest.contexts.export_context` leaves out
  `file-history/<claude_session_id>/` (it changes ADR-072 §2).
  The copies Claude Code keeps before each edit are no
  part of the conversation; the files themselves are in the workspace (whose checkpoint part held only what git did
  not, section 1; since 2026-12-12 a checkpoint holds no workspace at all) or on GitHub.
  The resume needs only the conversation file (the spike of ADR-072 §2); what a restored
  session lacks is Claude Code's rewind of file edits made before the restore.
  The runner drops the same directory
  from the archive of an older guest before sealing (`agent_runner.contexts.gitpart`,
  `agent_runner.contexts.checkpoint`).
  The guest's `stage` still accepts `transcript/file-history/<id>/`, so an older
  checkpoint restores as before.
- **B. The object limit of a checkpoint defaults to 32 MiB; a log keeps its own limit.**
  `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES` defaults to 33554432 (8 GiB before), the value the production hub runs with.
  A
  larger checkpoint is refused as before (`413 quota_exceeded`, scope `object`) and stays on its runner device: the
  runner keeps its local copy and reports it (ADR-072 §6).
  Refusing to store is no deletion; the refusal writes the
  audit row `session.context_refused` as before and removes nothing.
  A later checkpoint of the same session above that
  limit is not sent again: the runner keeps it local the same way (`upload_skipped`, ADR-072 §6), so each such session
  is audited at its first refusal and does not send 30 MiB every 10 minutes for nothing.
  The limit bounds checkpoints
  only: a log (ADR-080, up to `AGENT_RUNNER_LOG_MAX_MIB`, 256 MiB) has its own object limit
  `AGENT_HUB_LOG_MAX_OBJECT_BYTES` (default 8 GiB, the former shared limit, so logs are unchanged); a refusal names the
  limit that applied.
- **C. A checkpoint holds no bundle of `github.bundle`** (owner's decision of 2026-12-09).
  The runner leaves
  `bundles/<owner>/<name>/git.bundle` out before sealing and keeps its directory (`agent_runner.contexts.gitpart`):
  GitHub holds its commits, and one bundle of this repository (44 MB, gzip does not shrink it) is above 32 MiB on its
  own.
  A restore names every bundle it left out in the restore note, to fetch again with `github.bundle` before a
  clone (`archive.Context.bundles`, `restore.pending_text`); nothing else reads the file (the A38 hold and the
  public-repository check read the operations).
  The log line `checkpoint_taken` counts it (`bundle_files`,
  `bundle_bytes`).

No migration and no change of the hub API or the contracts; the guest and the runner leave the file history out
(ADR-072 addendum 2026-12-08).
Nothing is deleted: the checkpoints already stored stay under the rules of section 1,
and nothing of E-66 is decided here.

## Addendum 2026-12-08: a refused checkpoint stores nothing
**Measured** (production hub, 2026-12-08; the database figures read-only by an operator, the audit read through the
platform): `hub.context_chunk` held 78 GB for about 19.5 GB of live chunks; 173 objects in state `uploading` held
2 594 chunks (5.2 GB, the operator's measured sum; 2 594 full chunks of 2 097 180 bytes would be 5.44 GB, so not
every chunk was full or the sum counts another unit), all created that day; the hub database held 99 GB (39 GB on
2026-12-04).
The TOAST counters since their last reset (its time is not known) name 238.7 million rows inserted and
247.1 million deleted, about 475 GB at about 2 KB a TOAST row.

**Two sources of churn, one after the other.**

1. *Large accepted checkpoints* (until the object limit took effect).
   Every save writes the whole archive again and the
   commit deletes the one before (section 1).
   The checkpoints held Claude Code's file history (addendum above, A): up to
   1 585 MiB, one task saved 1.35 GB every ten minutes while it worked.
   With the default autovacuum the dead space was
   reused late.
   This is the larger part of the counters above and of the growth of the hub database from 39 GB
   (2026-12-04) to 99 GB; the
   file-history change (A, on `develop`, not yet in the production release) and the faster vacuum of the open pull
   requests on this table address it.
2. *Refused uploads* (since the object limit took effect).
   The production hub runs the object limit of 32 MiB (addendum
   above, B) while its release still exports the file history, so long tasks produce checkpoints above 32 MiB.
   The hub
   refused each one only at the chunk that crossed the limit (`agent_hub.contexts.store.put_chunk`).
   The audit has no
   `session.context_refused` on 2026-12-07 and 3 on 2026-12-08 before 10:00 UTC; then 123 in 10-11 UTC, 542 in 10-16
   UTC, 999 in 15:55-21:55 UTC (hourly peak 203 in 20-21 UTC), 1 603 up to 22:16 UTC.
   Each of the 57 rows read
   (21:30-22:16 UTC) names scope
   `object`, `used` 31 457 700 - exactly 15 stored chunks of 2 097 180 bytes - and another object; 2 594 / 173 = 15.0
   chunks per `uploading` object.
   The runner ends a refused object `refused`, keeps its copy and takes the next
   checkpoint at the next end of a turn or after `CONTEXT_INTERVAL_SECONDS` (600) of work under a new object ID, which
   is refused again after 15 chunks (one task: 38 turns, 29 refusals).
   If every refusal stored 15 chunks like those
   read, the day's 1 603 refusals wrote 50.4 GB (47.0 GiB) that nothing could complete, in about twelve hours.
   Accepted checkpoints of that time were small (sampled `session.context_saved`: 0.9 to 2.0 MB).

**The change (source 2).**
A chunk may name `size`, the sealed bytes of the whole object (its manifest's `size`).
The
hub refuses an object declared above its limit at the first chunk sent, before anything of it is stored, with the same
`413 quota_exceeded` (scope `object`); the audit row `session.context_refused` names the declared size as `declared`.
The hub tells a runner that it takes `size` with the device state section `contexts` (`api` and the two object limits,
`agent_hub.contexts.device_state`); the runner sends `size` only to such a hub
(`agent_runner.contexts.checkpoint.declares_size`), so a hub and a runner of different releases keep the behaviour of
the older one.
The hub decides whether an object is stored.
Since 2026-12-09 the runner also remembers the limit a
refusal of scope `object` named for its session and does not send a later checkpoint of that session above it
(`ContextEnv.object_limits`, log line `upload_skipped`); that first refusal now stores nothing either, so the two
together keep every refused checkpoint out of `hub.context_chunk`.
Nothing is
deleted that is not deleted today; what a refusal of an older runner stored stays until `contexts.expire`, as before.

**Expected.**
Refused checkpoints write nothing into `hub.context_chunk`: 0 instead of 15 chunks per refusal, and the
`uploading` objects hold only the uploads in progress instead of 5.2 GB.
What remains is the churn of the accepted
checkpoints (source 1), small once the file history is left out; the reuse of its dead space is the faster vacuum of
the open pull requests on this table.
With both, the table grows no further than its live chunks - about 13 GB of
checkpoints and 1.3 GB of logs on 2026-12-08, falling as tasks replace their old large checkpoints - plus the uploads
in flight and the vacuum's slack.
The file gives back the space already lost only with the one-time reclaim
(`agent-hub storage-reclaim`, runbook hub-storage, section 4); until then it reuses it.

**Open.** (1) Which part of a checkpoint above 32 MiB is not the file history is not measured: the hub holds only
sealed chunks (ADR-003); the runner's log line `checkpoint_taken` names `history_bytes` and `stored_bytes` per
checkpoint once the release of addendum A runs. (2) Whether every refusal left 15 chunks is shown for the 57 rows read,
not for all.
The audit shows about 1 000 refusals in the six hours before 22:00 UTC, while 173 `uploading` objects
were counted around 22:00; with `contexts.expire` at six hours both cannot hold at the same moment, and the hub has no
other path that deletes an `uploading` object of an open task, so the six-hour wait of every refused upload is not
confirmed.
The count of the `uploading` objects per creation hour would settle it. (3) The reset time of the TOAST
counters is not known, so the share of each source in them is an estimate. (4) What a closed task keeps (30 days,
section 1) stays the owner's decision under rule E-66.

## Addendum (2026-12-12): no logs and no workspace copies at the hub

Owner decision of 2026-12-12, verbatim: "agent hub soll keine code kopieren speichern, das macht git".
From then on `hub.context_object` and `hub.context_chunk` grow by checkpoints only: the hub takes no object of kind `log` (the full output of a test run, a work VM job, a job on a Mac or a CI check; ADR-080, addendum) and none of kind `workspace` (the copy of a workspace or head archive a handed test run or CI check carried; ADR-631, addendum).
A `workvm.run` event keeps no output (section on events above); its event names only the size of the output and that it stays on the job's machine.
The logs and workspace copies stored before stay (E-66) and are counted in the figures above; the log quota and the log limit of section B (`AGENT_HUB_LOG_*`) bound nothing any more.
Since the owner's decision of 2026-12-15 the operator may delete those logs by hand with the classes `log-stored` and `log-archive` (second addendum 2026-12-15 below).

## Deviation from DESIGN.md
None beyond ADR-001.

## Addendum 2026-12-12: stored operations carry no file contents

The owner's decision of 2026-12-12, verbatim: "agent hub soll keine code kopieren speichern, das macht git".
The rule of this ADR since then - a checkpoint holds no workspace, the hub stores no copies of code ([E-67](../KONZEPT.md#e-67)) -
holds for every event and row of the hub, not only for checkpoints, and without exception: the hub stores no copy of
code or of a file's content in any form, also not sealed.
What the hub needs to show what happened is metadata.
The
one place where file contents the session read or wrote remain is, by the owner's decision, the conversation a
checkpoint carries (the transcript with its tool results and tool inputs, [ADR-072 addendum
2026-12-12](072-session-context-resume.md#addendum-2026-12-12-a-checkpoint-holds-no-workspace),
[E-67](../KONZEPT.md#e-67)): the hub needs it to continue a session.

1. **Operations.**
   The `operation.params` and `operation.result` events carry a stored form
   (`agent_runner.operations.contentfree`, 03-api.md section 10 "Stored forms"): a standard input, a content to write, a
   request body, an output, a content read, a response body by its size and SHA-256; a command by its program name only (its
   first whitespace-separated word, at most 64 characters, and only when it is a plain word `[A-Za-z0-9._/+-]`, else
   nothing - already a first line can be code: `python3 -c`, `echo '...' >> f.py`, `sed -i`, `printf`) with the whole
   command's size, SHA-256 and line count (`host.exec`, `test.run`, and `workvm.request`, whose script sizes the VM); the patches of `github.get_pull_request` and the log excerpts of
   `github.get_job_logs` are left out (with the number of excerpts).
   The session gets the whole result with its
   answer from the device that ran the operation, which keeps it only in its own store sealed with the task's key.
2. **Runs.**
   `test.run` and `workvm.run` events carry no output (`tail`, `output`), only its size, and the command's
   program name as above with the whole command's size, SHA-256 and line count.
   A longer output is no longer kept as a `log` object either (addendum "no copies of code" above).
3. **The laptop bridge** (ADR-904 addendum 2026-12-12): the device's whole parameters and the bridge's answer pass
   through the hub's memory only.
4. **What is lost**: a person no longer reads output, patches or contents on the platform's pages; the original of a
   duplicate on another device answers the stored form (no `test.run` is handed to another device since the ADR-631 addendum of 2026-12-12) with every missing content marked (an output or a body empty and `truncated`, a
   pull request whose patches were left out `truncated`, a job's excerpts empty and `cut`, a `host.file` read's
   content empty while `bytes` keeps its size, a `tail` that says the output stayed on the device that ran it).
   This
   marking holds only on updated runners: until every runner of an organization runs this change, an older runner
   answers a duplicate or a handed `test.run` with an updated runner's stored form unmarked
   (`contracts/changes/stored-forms-without-file-contents.md`, "Roll-out").
   An operation that a
   central executor runs (ADR-538 step P4, not yet taken by the runners) would reach its session only through the
   hub: before that step its content needs a path through the hub's memory like the bridge's.
5. **Nothing stored is deleted** (E-66): events and rows written before keep their content; the contracts accept both
   forms.
   Tests prove that the stored events of these paths carry no content (`tests/platform/runner/operations/
   test_contentfree.py`, the producers' tests, `tests/platform/hub/hostbridge`).
6. **Open conflict with E-78, for the owner.**
   [KONZEPT E-78](../KONZEPT.md#e-78) point 2 wants everything a device
   holds, except the disks of its VMs and its sign-in key, to reach the hub through the background synchronisation,
   content the hub must not read as ciphertext.
   Since this addendum the whole parameters and results of an operation
   stay only in the runner's own store (point 1; 03-api.md section 10 "Stored forms"), because the owner's decision of
   2026-12-12 forbids the hub even a sealed copy.
   The two rules contradict each other for this content; this addendum
   does not decide between them and changes no code for it - the owner decides.

## Addendum 2026-12-14: what nothing reads is deleted (superseded the same day)

**Superseded on 2026-12-14.**
Later the same day the owner chose decision B, a narrower cleanup instead of the full drop of the six archives that this addendum describes (DFXswiss/agent#1133).
The owner's words, verbatim: „der hub speichert alles was der hub bekommt, nicht was local passiert“ and „diese Dinge löschen“.
The drop is not retired: migration `20261214104832_drop_unneeded_archives` is on develop and stays as merged, since a merged migration never changes.
It drops the six archives with their rows wherever it runs; DEV and STG ran it and lost the archive rows of before.
Migration `20261214151831_restore_archives` creates the six archives again with their AFTER DELETE triggers wherever they are missing, and changes nothing where they exist; from then on the retention of the six live tables moves its rows into them as before (section 7, E-66).
The owner decided that production never runs the full drop (R2): `agent-hub migrate` records the drop without running it wherever the restore migration is loaded as well (`agent_hub.db.migrate.RECORDED_ONLY`, #1224), so the release needs no step by hand ([runbooks/hub-storage.md](../runbooks/hub-storage.md) §8).
A release from a commit with #1133 but without #1224 would run the full drop, and about 49 GB of archive rows would be lost.
An export file written while the drop stood has no archive rows and restores as it is.
The narrower cleanup follows in its own pull request.
The rest of this addendum describes the change as #1133 made it and the measurement it was based on; its code beyond the migration is reverted.

The owner's decision of 2026-12-14 (about 10:10 UTC), verbatim: „es zu wenig Speicherplatz auf der Festplatte hat, dann ist das nur der Fall, weil Dinge gespeichert wurden, die nicht gespeichert gehören. diese Dinge löschen.“
It amended [E-66](../KONZEPT.md#e-66) ([KONZEPT, amendment of 2026-12-14](../KONZEPT.md#e-66), superseded the same day).

**Measured** on the production hub on 2026-12-14 at 10:05 UTC (read-only): the backup disk (200 GiB) no longer holds a backup, and the owner decided not to enlarge it.
Database `agent_hub` 110 GB: `hub.context_chunk_removed` 45 GB (27 488 rows), `hub.context_chunk` 28 GB (53 752 rows), `hub.event` 21 GB, `hub.audit` 9277 MB, `hub.metric_sample_removed` 1758 MB, `hub.request_nonce_removed` 1188 MB, `hub.outbox_receipt` 883 MB, `hub.outbox_receipt_removed` 781 MB, `hub.metric_rollup` 438 MB, `hub.metric_sample` 403 MB.

**Why these rows are not needed.**
The archives `hub.<table>_removed` exist only by rule E-66 (section 7, migration `20261210092541_removed_archives`): an AFTER DELETE trigger copies each row the retention removes, and `hub.refuse_change()` makes the archive append-only, also for the owner.
No API and no reader reads them (section 7; `agent_hub.contexts.store`): the replay check of the signature gate, the resend check of the outbox, the charts and the restore of a checkpoint read only the live tables.
The only reader was the org export (`agent_hub.backup.tables`) and its restore, and nothing purged them.
The draft DFXswiss/agent#1016 (task 01a2699c: its start commit and 13 read-only queries) prepared this cleanup and waited for the owner's decision.

**The change.**
Hub migration `20261214104832_drop_unneeded_archives` drops, for six archives, the AFTER DELETE trigger on the live table, the archive table and its trigger function.
From then on the retention jobs that already exist delete again, each with its number unchanged, and these numbers are the rule that keeps the tables from growing again:

- Table: `context_chunk_removed`
  - Size on 2026-12-14: 45 GB, 27 488 rows
  - Retention of the live table, unchanged: one checkpoint per task at the commit of its successor (`AGENT_HUB_CONTEXT_KEEP` 1), closed tasks after `AGENT_HUB_CONTEXT_CLOSED_DAYS` (30 days), no log since 2026-12-12 (ADR-080 addendum; logs stored before go with a closed task after `AGENT_HUB_CONTEXT_CLOSED_DAYS`), uploads without a chunk for 6 h
  - Why nothing needs it: a removed checkpoint stays `context_missing` for a session, as before; `context_object_removed` keeps what existed
- Table: `attachment_chunk_removed`
  - Size on 2026-12-14: not among the ten largest tables (below 403 MB)
  - Retention of the live table, unchanged: uploads without a chunk for 6 h (`attachments.expire`)
  - Why nothing needs it: a removed attachment stays unavailable; `attachment_object_removed` keeps what existed
- Table: `outbox_receipt_removed`
  - Size on 2026-12-14: 781 MB
  - Retention of the live table, unchanged: 1 h below the device's position (`outbox.prune_receipts`)
  - Why nothing needs it: the resend check reads only the live table; an item's effect is in its own rows
- Table: `metric_sample_removed`
  - Size on 2026-12-14: 1758 MB
  - Retention of the live table, unchanged: raw samples 7 h (monitoring rollup pass)
  - Why nothing needs it: a sample is summed up in its 5-minute rollup and, for a session or work VM, in `metric_total` before it goes
- Table: `metric_rollup_removed`
  - Size on 2026-12-14: not among the ten largest tables (below 403 MB)
  - Retention of the live table, unchanged: 5-minute rollups 90 days (monitoring rollup pass)
  - Why nothing needs it: the charts read only the live table; the totals of a task are folded into `metric_total` once per bucket (ADR-477)
- Table: `request_nonce_removed`
  - Size on 2026-12-14: 1188 MB
  - Retention of the live table, unchanged: 600 s, the replay window (`request_nonce.purge` and every insert)
  - Why nothing needs it: the replay check reads only the live table, and a nonce outside the window is never checked again

**Kept.**
`context_object_removed` and `attachment_object_removed` stay: the metadata of what existed (IDs, owner, state, sizes, digest, times), no content, small.
`hub.audit`, the platform log, `hub.event`, `hub.row_history` and the rows of every live table are not touched, and they stay under E-66.
The owner columns of `hub.request_nonce` stay as well: the export of the live nonces selects by them.
`agent_hub.storage.history` lists the six live tables as exempt with the new class `deleted` and the reason per table; `ARCHIVED` keeps the two object tables.

**Locks and disk.**
The migration rewrites and scans no live table: `DROP TRIGGER` changes the catalog of the live table under its lock for that moment, and `DROP TABLE` gives the files of the archive back to the file system at the commit, without `VACUUM FULL`.
The hub stops only for the normal migration of the release ([runbooks/hub-storage.md](../runbooks/hub-storage.md) §8).

**Export and restore.**
An export no longer carries the six archives.
A restore of an export file of the schema right before this migration skips the rows of these archives, counts them per table (`skipped <table> <rows>` before `restored <rows>`) and does not fail; a file that names the migration and still holds such rows is refused (`schema`).
The previous hub code refuses to export against the new schema (its rules name the dropped tables) until the new code runs, as with every changed table.

**Expected.**
The database goes from about 110 GB to about 61 GB right after the release: about 49 GB of archives (45 GB + 1758 MB + 1188 MB + 781 MB, and the two archives not among the ten largest) are dropped.
The `pg_dump` shrinks correspondingly: the archives are about 45 of the about 69 GiB of the dump; the dump measured after the release tells the exact figure.

## Addendum 2026-12-14: the visibility map of the routing's tables

**Why.**
The prompt routing reads a session's transitions and refusals from partial indexes alone (migration `20261214164819_routing_indexes`), and a row on a page the visibility map does not mark all-visible is fetched from the table as well.
`hub.audit` and `hub.session_transition` only receive inserts, and with the server default (`autovacuum_vacuum_insert_scale_factor` 0.2) an insert-triggered vacuum came only after a fifth of the table was new: about 1.1 million transitions or 2.4 million audit rows at the size measured on 2026-12-14.

**The change.**
Migration `20261214231626_insert_vacuum_routing_tables` sets `autovacuum_vacuum_insert_scale_factor = 0` and `autovacuum_vacuum_insert_threshold = 10000` on both tables, so the unvacuumed tail of each stays at about 10,000 rows plus what arrives during the autovacuum naptime.
They are the second and third hub tables with storage parameters, after `hub.context_chunk` (addendum of 2026-12-08); they are storage parameters only, taken under a SHARE UPDATE EXCLUSIVE lock for the moment of the change, which blocks no read and no write.
Nothing is deleted or rewritten (E-66).

## Addendum B 2026-12-14: the archives receive only what the hub must keep

The owner's decision B of 2026-12-14, verbatim: „der hub speichert alles was der hub bekommt, nicht was local passiert“; „diese Dinge löschen“; „wir müssen aufhören dumme sachen zu speichern, dann reicht die platte locker“.
It amends [E-66](../KONZEPT.md#e-66) ([KONZEPT, amendment B of 2026-12-14](../KONZEPT.md#e-66)) and narrows the full drop of the addendum above.
Not needed: checkpoint chunks superseded within the same session, outbox receipts (`dfx_key_state` included), request nonces, metric samples that have a rollup.
Kept: the last checkpoint of each session, attachments, rollups, metric samples without a rollup for 90 days.

**Why.**
The archives grew by about 8.8 GB a day, measured on 2026-12-12 at 09:30 UTC ([measurement](../measurements/hub-db-size-2026-12-12.md) section 1) and on 2026-12-14 at 10:05 UTC (addendum above).
`hub.context_chunk_removed` grew from 29 GB to 45 GB (about 7.9 GB a day), `metric_sample_removed` from 0.8 GB to 1758 MB (about 0.47 GB a day).
`request_nonce_removed` grew from 0.7 GB to 1188 MB (about 0.24 GB a day), `outbox_receipt_removed` from 0.45 GB to 781 MB (about 0.16 GB a day).
Nothing reads an archive but the org export (`agent_hub.backup.tables`).

**The change.**
Hub migration `20261214164822_narrow_archives` changes the AFTER DELETE triggers of `20261210092541_removed_archives`, which `20261214151831_restore_archives` (DFXswiss/agent#1182) created again wherever the drop had removed them:

- `context_chunk`: a chunk is copied unless its object is a complete context checkpoint of a session that a newer complete context checkpoint of the same session supersedes, live or archived.
  This is the predicate of the class `checkpoint-superseded` of `agent-hub storage-cleanup` (`agent_hub.storage.classes.SUPERSEDED`, DFXswiss/agent#1127), inverted.
  The trigger becomes a deferred constraint trigger: the predicate needs the object in `context_object_removed`, so the decision waits for the commit, whatever the order of the deletes and of the AFTER triggers of a cascade.
  Cost per deleted chunk: a live successor is looked up by task, session and ID through the existing index `context_object_task (task_id, session_id, id DESC) WHERE state = 'complete'`, an archived one through `context_object_removed_session`; both are index lookups, so the cost does not grow with the live table.
  The task condition is exact: the hub writes an object's `task_id` and `session_id` from the session's own row (`contexts.store.own_session`) and changes neither later, so all objects of a session carry its one task.
  Without it the live lookup read every live object of the hub once per deleted chunk (no index starts with `session_id`).
  Measured on PostgreSQL 16 with 40,100 live objects: deleting 2,001 superseded checkpoints of one session in one transaction took 6.95 s in its COMMIT with the lookup by session and 0.06 s with the lookup by task; `test_narrowed_archives.py::test_a_live_successor_is_found_through_the_task_index` pins the index lookup in the trigger and in the class.
  On every hub a live older checkpoint whose newer one went while the chunk archive was dropped (DEV, STG) or before `20261215011719_empty_six_archives` emptied it (production, 2026-12-15) is not archived later either: the newer one's metadata in `context_object_removed` supersedes it.
- `metric_sample`: a sample is copied unless the rollup of its 5-minute bucket took it in: it counts for a rollup (`agent_hub.monitoring.rollup.ran`) and its `received_at` is at most `received_through` of that bucket's live rollup.
  `metric_rollup.received_through` is a new column: the rollup pass sets it to the newest `received_at` of the samples it took in, under the pass's late-commit bound, and a rollup written before the column (NULL) counts as not known.
  The bound: `received_through` is at most the start of the pass minus `LATE_COMMIT_SECONDS` (300 s, the assumption the pass's cursor already makes), because `received_at` is the start of the inserting transaction, not its commit (`agent_hub.monitoring.rollup.TAKEN_IN_THROUGH`).
  A sample whose transaction started before the newest sample a pass read but committed after that pass is therefore not counted as taken in, and is copied if its bucket became final meanwhile.
  Known limit of this decision: a sample whose inserting transaction runs longer than `LATE_COMMIT_SECONDS` (300 s) can commit below the bound of every later pass, so no pass touches its bucket for it.
  If it counts and its bucket's rollup has a `received_through` at or after its `received_at`, the trigger does not copy it when the pass prunes it, so unless another counted sample of the bucket made a pass recompute that rollup after its commit, it reaches no rollup and no archive.
  No statement or transaction timeout in `agent_hub` bounds the transaction that inserts a sample.
  A work VM sample that did not run, a sample that arrived after its bucket's rollup became final (also after a stalled pass) and a sample of a bucket without a rollup are copied; the class `sample-unrolled-expired` of #1127 keeps them 90 days.
- `metric_rollup`: every rollup is copied as before, now with `received_through`.
- `outbox_receipt`, `request_nonce`: the trigger and its function are dropped; the archive and its rows stay for the classes `receipt-archive` and `nonce-archive` of #1127.
- `attachment_object`, `attachment_chunk`, `context_object`: unchanged.

**Where this meets E-66.**
E-66 forbids deleting data the hub receives that is informative or useful.
None of the four classes is such data.
A superseded checkpoint is a local intermediate state of its session, whose successor holds the conversation it continues.
A receipt records only that and when an item arrived, while what the item changed is in its own rows; a repeated `dfx_key_state` announcement leaves no other trace, which the decision accepts.
A nonce only guards the replay check for 600 s, and a sample a rollup took in is summed up in that rollup.
The last checkpoint of each session, logs, uploads, the metadata of every removed object, attachments, rollups, samples without a rollup, `hub.row_history`, the events and the audit stay under E-66.
No audit row is changed or removed, and `audit verify` is not affected.
The one exception for the audit is ADR-063 §6 (the owner's decision of 2026-12-15): it removes the legacy read rows on the production hub once and sets a signed anchor from which `audit verify` proves the chain; that is its own step, not part of these classes.

**Stored rows.**
This migration deletes no stored row.
The rows archived until then were deleted on production at 03:40 UTC on 2026-12-15 by `20261215011719_empty_six_archives` (DFXswiss/agent#1256, merged and released, the owner's decision of 2026-12-15, addendum 2026-12-15 below); rows archived later go by hand with `agent-hub storage-cleanup` of #1127 after the owner's approval.
The class `sample-archive` judges an archived sample against the rollup that was live when the sample was pruned, as the trigger judges it at its delete: the sample counts as taken in only when it counts for a rollup and its `received_at` is at most `received_through` of that rollup.
That rollup is the first rollup of the sample's bucket archived at or after the sample (`removed_at`), else the live rollup of the bucket (Review 1 of 19c61ecb).
A rollup built after the sample was pruned never takes it in, archived or live (Review 2 of c8c4d73d): the class asks `received_through <= removed_at - LATE_COMMIT_SECONDS` of that rollup.
A later rollup of the bucket (the pass builds one for a later sample of a bucket that had none, or after it pruned the old one at 90 days, for a sample whose time the device chose) took in a counted sample received after that bound, because only a sample that counts touches its bucket for the pass (`ROLLUP`), so its `received_through` is later than that bound.
Until #1279 a sample that does not count (a stopped work VM's) touched its bucket too, and the pass could build a rollup of a bucket without one from older counted samples still raw in it, which `sample-archive` took as the rollup that took in an archived sample; #1279 lets only a counted sample touch a bucket.
The cap of a later rollup is later than that bound as well: a pass takes its start from a statement it runs once it holds the cursor's lock (`agent_hub.monitoring.rollup.STARTED`, #1279), which begins after the pass before it committed, so the start is later than the cursor that pass left, which is the pruning pass's start or later.
Before #1279 a pass started at the time of its locking statement, and PostgreSQL does not hand the cursor's lock to waiting passes in the order their statements began, so a pass that began waiting before the pruning pass's transaction and got the lock after it could cap its rollups below the bound and move the cursor back.
Known limit: a clock of the database host that steps back can still put a rollup's cap at or below the bound of a sample pruned before the step.
Before decision B the class counted every sample received within 6 h of its bucket's start, also one that arrived after a stalled pass had made the rollup final.
A rollup written before the column has no `received_through`, so its archived samples are not in `sample-archive` and go only through `sample-unrolled-expired`: archived samples whose rollup predates the column stay up to 90 days.

**Database states.**
A fresh database runs the drop `20261214104832_drop_unneeded_archives`, the restore `20261214151831_restore_archives`, this migration and `20261215011719_empty_six_archives` (DFXswiss/agent#1256), in that order.
Production's release of 2026-12-15 recorded the drop without running it (`agent_hub.db.migrate.RECORDED_ONLY`, DFXswiss/agent#1224) and applied the restore, which changed nothing there.
A later release of 2026-12-15 applied `20261215011719_empty_six_archives` on production at 03:40 UTC, without this migration: the six archives were emptied, and their full-copy triggers refill them until the release that carries this migration.
`20261215011719_empty_six_archives` is applied on DEV, STG and production; this migration's ID is the older one, so it arrives late everywhere, and `agent-hub migrate` applies it after the newer applied ID (ADR-504 section 3).
On DEV and STG, where the drop ran before the restore existed, the restore created the archives again, empty.
Arriving late, this migration narrows the copy triggers and deletes none of the rows the full-copy triggers took since the emptying; `test_narrowed_archives.py::test_a_late_narrowing_keeps_what_the_archives_took_since_the_emptying` probes that on a database of production's shape (the append-only guard stays enabled always, a second run is `unchanged`).
A fresh database applies it before the emptying; both orders end in the same state: the emptying truncates only archive tables and leaves the copy triggers as it finds them, and this migration deletes no row and changes only the copy triggers, the archive functions, one column and two indexes.
`test_narrowed_archives.py::test_both_orders_with_the_emptying_end_in_the_same_state` compares the catalog, the trigger functions and the rows of the two.
Tests apply the whole chain to a database of production's shape (archives, full-copy triggers, rows), to one whose drop was recorded by hand and to one that ran the drop before.

**Order.**
`agent-hub migrate` checks a `requires` line only against the files and applies an older pending ID after a newer applied one (ADR-504 section 3), so a restore applied after this migration would bring the full-copy triggers back.
This migration therefore refuses to run unless the restore is applied; it is never applied before the restore, and the restore is never applied after it.
The migration is idempotent: each step reads the catalog first, and a second run takes no lock on a live table.

**Locks.**
No live table is rewritten or scanned; replacing a trigger function takes no table lock; adding the column without a default and replacing the triggers of `context_chunk`, `outbox_receipt` and `request_nonce` hold the ACCESS EXCLUSIVE lock of their table for the catalog change within the runner's `lock_timeout`.
Two indexes on `context_object_removed` (`id`, and `session_id, id` of complete context checkpoints) let the trigger find an object and its successors without reading the whole archive; building them scans only that archive.
They are built last, after the lock on `context_chunk`, in the order a pruning delete of `context_object` takes the two (its cascade before its archive trigger), so the migration cannot deadlock with such a delete.

**Expected.**
Before, the archives grew by about 8.8 GB a day (measured 2026-12-12 to 2026-12-14; `context_chunk_removed` took 50 GB from 2026-12-10 to 2026-12-15).
Production's archives were emptied at 03:40 UTC on 2026-12-15 (`20261215011719_empty_six_archives`, addendum 2026-12-15) and refill with the full-copy triggers until this migration is released: measured on production in the night of 2026-12-15, 20 minutes after the emptying, `hub.context_chunk_removed` held 54 MB again (about 3.9 GB a day at night).
Once this migration is applied, only these still move into them: (a) the chunks of the last checkpoint of a session, when that checkpoint is deleted (logs and uploads alike), and (b) the samples no rollup took in; every rollup and attachment chunk as before (the rollup archive was empty on 2026-12-15, so is the attachment chunk archive).
Receipts and nonces add nothing.
(a): the live `context_chunk` file was 28 GB on 2026-12-14, of which 8.5 to 25 GB slack (measurement report section 2.1), so 3 to 19.5 GB of live chunks (the 19.5 GB measured on 2026-12-08, the 3 GB assumed, both in the measurement report).
If all of them turn over within the 30-day retention of closed tasks, that is about 0.1 to 0.65 GB a day (estimate); a task that goes on in a new session deletes its previous session's last checkpoint earlier, which this bound does not hold.
(b): the sample archive grew by about 0.47 GB a day for all samples (measured); the share without a rollup is not measured, so 0 to 0.47 GB a day (estimate); before the release the dry runs of `sample-archive` against `sample-unrolled-expired` measure it.
GB a day remain: about 0.1 to 1.1, estimate.
After the release a read-only measurement replaces it: the JSON line `{"measure": "growth", ...}` of `agent-hub storage-cleanup --measure` (`agent_hub.storage.measure.growth`: per archive and UTC day of the last 14 days `[day, rows, bytes]`, counted by `removed_at`, bytes the stored size of the rows).
With it, `SELECT pg_total_relation_size('hub.context_chunk_removed');` taken twice some hours apart gives the growth of the file with TOAST and indexes.
One session of 14 commits in 5 hours archived 421 MB before and archives one checkpoint now.
This migration removes no row itself (**Database states** for the rows already archived).

## Addendum 2026-12-15: the rows of the six archives are deleted

The owner's decision of 2026-12-15, verbatim: „löschen“.
It ends what R2 kept, the rows of the six archives; R2 itself stands: production still never runs `20261214104832_drop_unneeded_archives` (`RECORDED_ONLY`).
The owner took it after being shown, measured on production, that no page and no API of the hub reads these rows; the only reader is the org export.
It is a deviation from the rule that the hub never deletes such data (`CONTRIBUTING.md`, `REVIEW.md`), for exactly these six archives, once.

Production's release of 2026-12-15 recorded `20261214104832_drop_unneeded_archives` without running it (`RECORDED_ONLY`), and the restore changed nothing there, so the archives kept every row; the database was 119 GB, 56 GB of it archives.
Migration `20261215011719_empty_six_archives` empties each of the six archives that holds rows by `TRUNCATE` and leaves an empty one untouched (sizes measured on production on 2026-12-15):

- `hub.context_chunk_removed`: 50 GB
- `hub.metric_sample_removed`: 2.1 GB
- `hub.request_nonce_removed`: 1.5 GB
- `hub.outbox_receipt_removed`: 1.1 GB
- `hub.attachment_chunk_removed`: empty
- `hub.metric_rollup_removed`: empty

`TRUNCATE` keeps each table's catalog and gives the files of the heap, the TOAST table and the indexes back at the commit, about 54.7 GB of table data; for it the migration disables the archive's `<archive>_no_truncate` trigger and enables it always again in the same transaction.
Its last step fails if an append-only trigger (`<table>_no_change` or `<table>_no_truncate`) of any `*_removed` table of the schema, the two object archives included, is not enabled always at that point; its last step does not detect a missing trigger.
The `<archive>_no_truncate` trigger of an archive it empties (one of the six that holds rows) is enabled always by the migration itself, whatever its state before, so of the existing triggers only one it leaves untouched can fail the run: every `<table>_no_change`, and the `<table>_no_truncate` of an empty archive or of an object archive.
A missing `<archive>_no_truncate` of an archive with rows fails the run at its `DISABLE TRIGGER`, with nothing changed; every other missing trigger passes.
`hub.context_object_removed` and `hub.attachment_object_removed` (the metadata of removed objects), the copy triggers on the live tables, every live table, the audit, the events and `hub.row_history` stay as they are; the audit chain is not touched and stays verifiable.
On DEV and STG an archive that has collected rows since its restore is emptied as well; an empty one and a fresh database are not touched.
The rows come back only from a copy taken before, such as the restore point of the release (ADR-618 section 1).

## Addendum 2026-12-15 (second): the stored legacy of live checkpoints and logs is deleted

The owner decided on 2026-12-15, in the owner's session ("mach es selbst"), on the proposal to delete the legacy the hub stored before its bounds, as far as signatures, the audit hash chain and the restore stay intact.
It is a deviation from rule E-66 for the rows named here, removed by hand with `agent-hub storage-cleanup` and only for the classes the operator names ([runbook hub-storage](../runbooks/hub-storage.md) section 3).

Measured on production on 2026-12-15 (read only):

- Live context checkpoints larger than the bound of 32 MiB (`AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`), all sealed from 2026-12-03 to 2026-12-10: 71 of closed tasks (8.5 GB), 1 of a failed task (0.16 GB), 12 of idle tasks (1.6 GB).
  The bound was decided on 2026-12-08 and the production hub ran with it from that day (the two addenda of 2026-12-08, with the first refusals in the audit).
  It became the hub's default with the release of 2026-12-10 (#797, on `main` since 2026-12-10).
  The measurement nonetheless finds such checkpoints sealed up to 2026-12-10 and none sealed later; the reason for the ones of 2026-12-08 to 2026-12-10 is not recorded.
  The old ones stay live for 30 days after their task closed, those of an idle task for ever.
- Stored logs of test runs and work VM jobs (the hub takes none since 2026-12-12): 27,394 of closed tasks (1.4 GB), 683 of failed tasks (75 MB), 15,003 of idle tasks (0.8 GB), 1,259 of working tasks (43 MB).
  The logs of an idle task never expire.

The classes of `agent_hub.storage.classes`:

- `checkpoint-oversized`: a live complete context checkpoint above 32 MiB of a closed or failed task.
  A reopened task then starts from its messages (`context_missing`, ADR-072 section 7), as it does 30 days after its close.
- `checkpoint-oversized-idle`: the same for an idle task, a class of its own so that it is decided apart: the task's next prompt starts from its messages instead of the conversation.
- `log-stored`: a stored complete log of a task that is closed, failed or idle; the logs of a task a session works on stay until it is idle.
  The run's event (`test.run`, `workvm.run`) stays; the full output is no longer readable.
  The class `event-contents-2026-12` (addendum 2026-12-15 on event contents, below) removes a `workvm.run` event stored before 2026-12-14 above 8192 sealed bytes and leaves its placeholder in `hub.event_removed`; `test.run` events stay.
- `checkpoint-oversized-archive` and `log-archive`: the archived chunks of such checkpoints and of logs in `context_chunk_removed`.
  The live classes move what they remove into the archives through the copy triggers like every removal of the hub, so the operator names the archive class with its live class.

Each class also checks the time: a checkpoint only when it was sealed (`completed_at`) before 2026-12-11T00:00Z, a log only when the hub took it (`created_at`) before 2026-12-13T00:00Z.
So a checkpoint sealed later stays, also on a hub with a higher configured bound or after a change of the default; the cutoff of the logs is a safety net, since the hub takes no log since 2026-12-12.

What stays: the metadata of every removed object (`context_object_removed`, with its manifest and signature), every event (also `test.run` and `workvm.run`), the audit and its chain, `hub.row_history`.
These classes change or remove no event and no audit row, so `agent-hub audit verify` and the restore check of the events are not touched by them.
The space returns to the file system only with `agent-hub storage-reclaim --table context_chunk --table context_chunk_removed` (runbook section 4).

This addendum covers only the checkpoints and the logs.
The two other decisions of the owner of 2026-12-15 on the stored legacy are carried out by their own pull requests:

- The stored contents of the events `session.tool`, `operation.result`, `workvm.run` and `session.file` sealed before 2026-12-14T00:00Z above the cap of their kind are deleted ("Alles vor dem 14.12."), by #1303.
- The audit rows `read.device.pull`, `read.session.get_operation` and `read.session.get_subagent_result` of the bugs fixed by #1128 and #1019 are deleted with a new signed anchor of the audit chain ("Löschen mit neuem Ankerpunkt"), by #1302.

## Addendum 2026-12-15: the stored event contents of before 2026-12-14 above today's cap go, with a placeholder

The owner's decision of 2026-12-15, verbatim: „Event-Inhalte: Alle Events der Arten session.tool, operation.result, workvm.run und session.file, die vor dem 14.12.2026 00:00 UTC gespeichert wurden und grösser sind als die heutige Kürzungsgrenze ihrer Art, werden gelöscht – bei allen Tasks, auch laufenden (Owner: 'Alles vor dem 14.12.').
Umsetzung als Aufräum-Klasse des Hubs (storage-cleanup, mit Probelauf/dry run), keine Ad-hoc-SQL; die Lücke im Task-Verlauf soll im Web als 'Eintrag entfernt (Aufräumen 2026-12)' erkennbar sein statt still zu fehlen, soweit das ohne Signaturbruch der verbleibenden Events geht.“
It is a deviation from the rule that the hub never deletes such data ([E-66](../KONZEPT.md#e-66), `CONTRIBUTING.md`, `REVIEW.md`), for exactly these events, by hand.
Expected gain on production by the owner's measurement: about 8.5 GB (an extrapolation); the dry run gives the rows and sealed bytes per kind before the apply.

**Which events.**
Section 3 says why they were stored: until the owner's decisions of 2026-12-12 a tool call kept its input and result, an operation its whole result, a run the head and tail of its output and a file change its patch; the hub cannot shorten a sealed event, only remove it.
The cleanup class `event-contents-2026-12` of `agent-hub storage-cleanup` (`agent_hub.storage.contents`) names an event of the kinds `session.tool`, `operation.result`, `workvm.run` and `session.file` that the hub stored (`received_at`) before 2026-12-14 00:00 UTC and whose sealed content (`size`, the bytes of `ct`) is larger than 8192 bytes - in every task, running or not.
The hub never opens an event, so „today's cap of its kind“ has to be a stored size.
The class reads it as one bound for all four kinds: 8192 bytes of sealed content (the plaintext body JSON plus the 16-byte seal tag), the number of `agent_runner.sessions.clip.FIELD_CAP`.
That is a reading, not a cap the code applies in bytes: today's writer caps no event of these kinds in sealed bytes, only the characters of some fields.
For `session.tool` the runner caps each of `input`, `result_summary` and `input_summary` at 8192 characters, 24,576 characters together.
The body JSON is `json.dumps` with `ensure_ascii=False` (`agent_runner.crypto.encoding.body_json`): an ASCII character that JSON does not escape takes 1 byte, a quote, a backslash or a line break 2 bytes (`\"`, `\\`, `\n`), a non-ASCII character 2 to 4 bytes in UTF-8, most ASCII control characters 6 bytes (`\u001b`; tab, carriage return, backspace and form feed 2 bytes, like a line break).
So the three fields of an event within today's character cap take about 25 KB of ASCII text without characters JSON escapes (24,576 bytes),
up to about 49 KB when every character is one JSON writes as a 2-byte escape (2 × 24,576 = 49,152 bytes), up to about 98 KB of non-ASCII text (4 × 24,576 = 98,304 bytes) and at most about 148 KB of control characters JSON writes as `\u00XX` (6 × 24,576 = 147,456 bytes), each plus the other fields and the 16-byte tag.
For `workvm.run` the runner kept until 2026-12-12 the head and tail of a job's output, 8192 characters in all, and keeps none of it since: about 8 KB of ASCII output without escaped characters,
up to about 16 KB when every character is one JSON writes as a 2-byte escape (2 × 8192 = 16,384 bytes), and at most about 49 KB of control characters JSON writes as `\u00XX` (6 × 8192 = 49,152 bytes), each plus the run's other fields and the tag.
Events of these two kinds that stayed within those character caps but are larger than 8192 sealed bytes are removed as well.
For `operation.result` and `session.file` today's writer has no cap at all; the reduction of 2026-12-12 drops content instead of cutting it.
Today's writer stores facts only in these kinds; a `workvm.run` event was about 550 bytes of ciphertext in the measurement of 2026-12-12 ([measurement](../measurements/hub-db-size-2026-12-12.md) section 1).
How many events of before 2026-12-14 above the bound still carried content is not measured; an event at or below the bound stays, also when it carried content.
The dry run counts the events per kind before anything is removed.
The rule lives in the database (`hub.event_contents_2026_12`, migration `20261215135002_event_contents_cleanup`) and in Python; a test keeps the two equal.

**How.**
Like the terminal recordings (section 2): `hub.prune_event_contents` (owner's rights, fixed search path) is the only way such an event leaves the append-only table.
It removes only what the rule names; for `session.tool` and `session.file`, the kinds the audit job summarised when these events were stored (before 2026-12-14; ADR-063 section 4), only at or below the job's cover, so every removed event is counted in an `event.append_batch` row first.
`hub.refuse_change()` lets exactly that delete through while the transaction-local `hub.prune` is `event-contents-2026-12`.
The function adds count, XOR of the seqs and bytes to `hub.event_pruned`, as for terminal output.
The class finds its events in one read of `hub.event` and removes them scope by scope in batches (`--batch`, default 2000), each its own short transaction; it can be stopped and run again, and a second run finds nothing.
Its dry run adds the rows and sealed bytes per kind (`"kinds"`), the bytes its apply reports.
No job runs it: the operator applies it after the owner saw the dry run ([Runbook hub-storage](../runbooks/hub-storage.md) section 3).

**Signatures stay intact.**
An event's signature covers its own header and ciphertext only (04-crypto.md section 4.3); no event names the bytes or the hash of another, and the per-scope `scope_seq` is the hub's numbering, not part of any signature.
Removing an event therefore changes nothing a kept event proves: every kept event is the signed original, byte for byte.
The restore (`agent_hub.backup.restore.verify_events`) checks every kept signature and that the kept events and the pruned count make up each scope's head with matching XORs; `tests/platform/hub/backup/test_pruned_contents.py` exports and restores an org after the class ran.
The audit chain is not touched: the audit rows of the removed events stay and still verify (`agent-hub audit verify`).

**The gap in the history.**
For every removed event the function writes one row of `hub.event_removed`: its scope and seq, its ID and the plaintext header facts the hub stored beside the sealed content anyway (organization, workgroup, task, session, author, kind, `ts`), its size and times, and the reason `cleanup-2026-12` - no content, no signature.
The table is append-only (only the function writes it; the writer reads it) and goes with the org export.
`GET /v1/scopes/{scope_id}/removed-events?task=` (03-api.md section 4.4, read log `read.scope.removed_events`) answers a task's placeholders, and the web's chat and tab "Claude Code" show each where the event stood as the neutral row „Eintrag entfernt (Aufräumen 2026-12)“ / "Entry removed (cleanup 2026-12)".
A placeholder is the hub's statement, not a signed event: the web shows it like an unverifiable item, never as content.

**Confirmed by the owner.**
The class uses one bound of 8192 bytes of sealed content for all four kinds, the reading of „heutige Kürzungsgrenze“ as option A.
The owner confirmed it on 2026-12-15 („Keep 8192 bytes (A)“) and again on 2026-12-16 („Die Grössengrenze bleibt A (8192 Byte)“).
It removes `session.tool` and `workvm.run` events that were within today's (or, for runs, the former) character cap but above 8192 sealed bytes, and it keeps smaller events that still carried content.
The alternatives were not chosen: a bound per kind (for example the sealed upper bound of the character cap for `session.tool`, about 148 KB, and a small one for `workvm.run`), or every event of the four kinds of before 2026-12-14 whatever its size.
