# Runbook: hub storage

Scope: the storage bounds of the hub ([ADR-111](../adr/111-bounded-hub-storage.md), HOT-37 parts 1 and 2), the
one-time cleanup of what was stored before them, giving the space back to the file system and the growth alert.
Commands run on the hub device with the hub's environment (`AGENT_HUB_*`), like `agent-hub migrate`.

Since rule [E-66](../KONZEPT.md#e-66) (2026-12-08, ADR-111 §7) the hub does not delete what it received: the bounds
below bound the **live** tables, what readers load.
What leaves a live table of the checkpoint or attachment objects moves into its archive
`hub.<table>_removed` (migration `20261210092541_removed_archives`), and every other delete or overwrite of a kept
table is kept in `hub.row_history` (migration `20261210092540_row_history`).
The database therefore grows with `row_history` and the two object archives; section 6 says how to size the disk.
Since the owner's decision of 2026-12-14 ([E-66](../KONZEPT.md#e-66) amendment, ADR-111 addendum 2026-12-14) the
chunks, receipts, samples, rollups and nonces are deleted by their retention again, without an archive; only the
checkpoint and attachment objects still move to `hub.<table>_removed` (section 8).

## 1. What bounds what

- Data: Context checkpoints
  - Bound of the live table: the transcript (without Claude Code's `file-history`) and a git reference, no workspace - the hub stores no copies of code (rule E-67, ADR-072 addendum 2026-12-12; checkpoints sealed before still hold what git did not hold and stay until a newer one of their task replaces them, E-66); at most `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES` (32 MiB) each;
    `AGENT_HUB_CONTEXT_KEEP` (1) per task; a closed task's after `AGENT_HUB_CONTEXT_CLOSED_DAYS` (30) days; the space of what went is reused once vacuum cleans the index, at about 2 % dead pages of the TOAST (vacuum after fixed dead-row thresholds, migration `0107_context_chunk_autovacuum`)
  - Where: the guest's export; the runner before sealing; the commit; job `storage.context_retention` (hourly); autovacuum
  - What is kept: `context_object_removed` (the object's metadata); the chunks are deleted (section 8)
- Data: Logs of test runs and work VM jobs
  - Bound of the live table: no new log is stored since 2026-12-12 (ADR-080 addendum of 2026-12-12: the hub takes no object of kind `log`), so `AGENT_HUB_LOG_KEEP`, `AGENT_HUB_LOG_ORG_BYTES` and `AGENT_HUB_LOG_MAX_OBJECT_BYTES` bound nothing;
    the logs stored before go a closed task's `AGENT_HUB_CONTEXT_CLOSED_DAYS` (30) days after it closed
  - Where: job `storage.context_retention` (hourly); the commit no longer prunes logs (no log is stored since 2026-12-12)
  - What is kept: `context_object_removed` (the object's metadata); the chunks are deleted (section 8)
- Data: Terminal recording (`session.terminal`)
  - Bound of the live table: none (rule E-46): the hub refuses the kind; every stored event goes
  - Where: `storage-cleanup --phase terminal` once (section 3), `hub.prune_terminal`
  - What is kept: nothing: a recorded exception to E-66 until the owner decides between E-46 and E-66
- Data: Tool, file and run events
  - Bound of the live table: `input`, `result_summary` and `input_summary` at most 8192 characters; a `session.file` holds no patch since the owner decision of 2026-12-12 (ADR-025 addendum);
    `workvm.run` and `test.run` no output and only the command's program name (with its size, SHA-256 and line count) since the owner decision of 2026-12-12 (before: the output's head and tail, 8192), the whole output in its log
  - Where: the runner before sealing
  - What is kept: the events (append-only)
- Data: Outbox receipts
  - Bound of the live table: an hour, below the device's position
  - Where: job `outbox.prune_receipts` (10 min)
  - What is kept: nothing: deleted since 2026-12-14 (section 8)
- Data: Raw metric samples
  - Bound of the live table: 7 hours (rollups 90 days)
  - Where: the rollup pass (5 min)
  - What is kept: nothing: samples and rollups are deleted since 2026-12-14 (section 8)
- Data: Request nonces
  - Bound of the live table: 600 s, the replay window
  - Where: job `request_nonce.purge` and every insert
  - What is kept: nothing: deleted since 2026-12-14 (section 8)
- Data: Every other table
  - Bound of the live table: its named bound
  - Where: `agent_hub.storage.bounds`, checked by `test_bounds.py`
  - What is kept: `row_history` or exempt with its reason: `agent_hub.storage.history`, checked by its guard test

A context checkpoint holds no bundle of `github.bundle`: the runner leaves them out (ADR-111 addendum of 2026-12-08,
point C).

**The hub stores no copies of code** ([E-67](../KONZEPT.md#e-67), [ADR-072 addendum 2026-12-12](../adr/072-session-context-resume.md#addendum-2026-12-12-a-checkpoint-holds-no-workspace)):
since that runner release no checkpoint holds a workspace, whatever the guest of a VM exports - the runner leaves every
`work/` member out before it seals anything.
Check it on a device: every log line `checkpoint_taken` names
`stored_workspace_bytes=0` beside the measured `workspace_bytes` and `unsaved=<files git does not hold>`; a new
checkpoint is the size of its conversation.
On 2026-12-12, before the release, `hub.context_chunk` held 28 GB live
(39,161 complete checkpoints of 1,076 tasks, the largest 454 MB) and `hub.context_chunk_removed` 33 GB.
The checkpoints
sealed before stay until a newer one of their task replaces them under section 1; then their metadata moves to
`context_object_removed` and, since 2026-12-14, their chunks are deleted without a copy (section 8).

## 2. Rollout

1. Migrate the hub (`agent-hub migrate`: migration `0051_storage_bounds`, no lock on the event table) and start the
   release.
   The jobs start to bound what is new and work through the backlog of receipts and samples in small steps;
   nothing deletes terminal events until the cleanup of section 3 runs.
   Check first that the migration is in place:
   `SELECT to_regclass('hub.event_pruned'), to_regprocedure('hub.prune_terminal(uuid,bigint[],timestamptz)');`
   names both (neither NULL).
2. Update the runners (the caps of tool, file and run outputs; runner migration `0043_git_tree` came with part 1).
3. Run the cleanup (section 3) and give the space back (section 4).
4. Set `AGENT_HUB_TEXTFILE_DIR` to the textfile directory of the hub host's node_exporter (section 5) and
   `AGENT_HUB_DATA_VOLUME_DIR` to a directory on the database's file system (section 7).

The rollout of E-66 (migrations `20261210092540_row_history` and `20261210092541_removed_archives`) has a precondition: before it is
deployed, measure the growth and the free disk and size the data disk (section 6).

## 3. One-time cleanup of the backlog

```sh
agent-hub storage-cleanup --kinds                  # every default phase (terminal)
agent-hub storage-cleanup --phase terminal         # one phase (repeatable): terminal, browser
agent-hub storage-cleanup --phase browser          # never in a default run: the browser's record (done on production 2026-12-12)
```

- Since E-66 the phases for checkpoints, receipts and samples and the option for the closed days are gone: the jobs
  remove such rows themselves (since 2026-12-14 without a copy, but for the checkpoint metadata; section 8).
  Only `terminal` and `browser` remain, the recorded exception
  of rule E-46 (ADR-111 §2).

- `--phase browser` removes every stored `browser.action` event - the platform browser's record, with a JPEG of the
  page per action until 2026-12-12 and text only since (ADR-085 amendment: the hub stores no pictures) - through
  `hub.prune_browser`, accounted for in `event_pruned` like the terminal events.
  The hub cannot tell the sealed
  entries apart, so the phase removes the text record too (rule E-66).
  Done on production: on 2026-12-12 it removed
  all 19,155 stored `browser.action` events (1.13 GB) from the production hub; for DEV and STG no run is recorded.
  New actions keep arriving, without pictures.
  Still stored: the pictures of the checks for humans in the `verify`
  responses written before 2026-12-12 (sealed rows of `hub.device_response`, not cleaned, E-66) and the pictures
  inside the session context checkpoints stored before that day (ADR-072 addendum).

- Runs beside the live hub as its writer role; every terminal or browser batch is deleted in its own short
  transaction, with a pause of `--pause-ms` (default 50) after every batch of `--batch` (default 2000).
  Stop it at any
  time (Ctrl-C) and start it again: it finds its remaining work anew.
- Output, one JSON line each: `{"before": {database, tables, kinds}}`, one `{"phase", "removed", "bytes", "seconds"}`
  per phase, `{"after": …}`.
  Keep the lines in the incident or change record: they are the measurement.
- Exit codes: 0 done, 2 configuration error, 3 database not reachable.
- After `--phase terminal`, as the owner or writer role: `SELECT count(*) FROM hub.event WHERE kind =
  'session.terminal';` is 0, and every scope still adds up -
  `SELECT h.scope_id FROM hub.scope_head h LEFT JOIN hub.event_pruned p USING (scope_id) WHERE h.seq <> (SELECT
  count(*) FROM hub.event e WHERE e.scope_id = h.scope_id) + COALESCE(p.events, 0);` returns no row.
  A restore check of
  an export (`agent-hub restore` into an empty database) verifies the same with the XOR of the seqs.
- The deletion cannot be undone: only a backup taken before it still holds the recordings.
  Remove those backups too
  when their retention allows, so that no copy of the recordings is kept (rule E-46).
- The database file does not shrink yet: the freed space is reused by new rows (autovacuum).

## 4. Giving the space back

```sh
AGENT_HUB_OWNER_DATABASE=… agent-hub storage-reclaim                  # VACUUM (FULL, ANALYZE), table by table
AGENT_HUB_OWNER_DATABASE=… agent-hub storage-reclaim --table event    # one table (repeatable)
AGENT_HUB_OWNER_DATABASE=… agent-hub storage-reclaim --plain          # without FULL: no exclusive lock
```

- Tables, small first after the cleanup: `outbox_receipt`, `metric_sample`, `context_object`, `context_chunk`, `event`.
  Since 2026-12-14 only `context_object` and `attachment_object` still move their removed rows to an archive; the
  deleted rows of `context_chunk`, `outbox_receipt`, `metric_sample`, `metric_rollup`, `request_nonce` and
  `attachment_chunk` are gone, so their space is free for reuse and a `VACUUM FULL` gives it back (section 8).
- As the owner role only (like `migrate`), at a quiet time.
  `VACUUM FULL` writes the live rows of a table into a new
  file before it drops the old one: the disk needs free space of the size of the live rows of that table (measure with
  the `after` line of the cleanup).
  Without that room, reclaim the small tables first (they free the room for the
  next), or use `--plain` (the space is then reused by the table, not given back).
- It holds an `ACCESS EXCLUSIVE` lock on one table while it copies - about a minute per GB left.
  Readers and writers
  of that table wait, and each waiting request holds a connection of the hub's pool; for `event` the live view of the
  browsers pauses.
  A table of a few GB pauses the hub for minutes; device pushes and checkpoint uploads are retried by
  the runner.
- **`context_chunk` holds tens of GB** (43 GB of live chunks on 2026-12-08, ADR-111 addendum): its `VACUUM FULL`
  takes 40 minutes or more, in which the restore downloads wait too and the waiting requests can use up the pool and
  stall the whole hub.
  Run `--table context_chunk` only in a maintenance window with the hub stopped, or use `--plain`.
- Each table's lock is awaited at most `--lock-timeout-ms` (default 5000): a busy table is skipped, reported as
  `{"table", "skipped": "lock_timeout"}` and the command exits 1 - run it again for that table.
- One JSON line per table: `{"table", "before", "after", "seconds"}` in bytes with indexes and TOAST.
- Why not `pg_repack`: ADR-111 §1.

## 5. The growth alert

- `AGENT_HUB_TEXTFILE_DIR=<the node_exporter textfile directory>`: the job `storage.textfile` writes `agent_hub.prom`
  every minute (database and table sizes, active tasks, `agent_hub_database_bytes_per_active_task`).
  The hub user
  needs write access to that directory.
- Alert `agent-hub-database-per-task` (warning, 30 min): above 50 MiB per active task.
  Look at `agent_hub_table_bytes`:
  a live table that grew has lost its bound (`agent_hub.storage.bounds`).
  Since E-66 the archives
  (`*_removed`) and `row_history` grow by design and raise the figure as well: then size the disk (section 6); never
  delete from them.
  Since 2026-12-14 only `context_object_removed` and `attachment_object_removed` remain of the archives (section 8).

## 6. Growth under E-66 and sizing the disk

Under E-66 nothing the hub received was deleted, so the database grew; since 2026-12-14 the chunks, receipts,
samples, rollups and nonces are deleted again (section 8), and the figures below for them are the state before.
The expected growth per table, each figure with
its basis (cadence in the code with file and line, the measurement of 1 December, the row size from the column list),
is the table of [ADR-111](../adr/111-bounded-hub-storage.md) §7.
In short: about 352 MB a day for receipts, raw
samples and (from day 90) rollups; the checkpoint archives at most about 19 GB a day (0.8 GB/h on 30 November,
smaller since, no figure since - the main risk; a runner takes one checkpoint per main session at each end of a turn
and one per 600 s of work within a turn, counted from the prompt that opens the turn, so
`session.context_saved` rows of one session seconds apart at every turn's end mean a runner of a release before 2026-12-14); in `row_history` up to 2.9 MB a day per session that makes requests
all day (`usage_counter`, one item per 10 s), up to 2.9 MB per device (capacity, a heartbeat per 15 s) and up to
115 MB per device whose full VM start queue changes at every 15 s sample, about 0.06-0.1 MB per subscription for the
quota readings and from day 90 about 0.09 MB per subscription for the samples; about 0.2 KB per signed request in
`request_nonce_removed` (until 2026-12-14: moved 600 s after the request, kept for ever).
The repository names no
count of signed requests, sessions, devices or subscriptions: measure them.
Since 2026-12-14 the receipts, samples, rollups, nonces and the checkpoint chunks no longer grow the database: their
archives are dropped (section 8).

Before deploying E-66:

1. Measure the daily sum of the checkpoint sizes from the audit, as the owner or writer role:
   `SELECT date_trunc('day', at) AS day, sum((detail->>'size')::bigint) AS bytes FROM hub.audit WHERE action =
   'session.context_saved' AND at > now() - interval '14 days' GROUP BY 1 ORDER BY 1;`
2. Measure the counts the table multiplies: sessions with requests in the last day
   (`SELECT count(*) FROM hub.usage_counter WHERE updated_at > now() - interval '1 day';`), active devices
   (`SELECT count(*) FROM hub.device WHERE state = 'active';`) and Claude subscription records
   (`SELECT count(*) FROM hub.credential WHERE kind = 'claude_subscription';`).
3. Measure the free space of the hub's data disk (`df -h` of the PostgreSQL data directory) and the database size
   (`SELECT pg_database_size(current_database());`).
4. Size the data disk for the measured daily checkpoint bytes plus the other rows of the table for the measured counts,
   over the time until the next resize, with margin.
   The data disk was 95 % full on 30 November (ADR-111): do not deploy
   E-66 onto a disk without that room.
5. Export before the migration (or after the new code runs): during the rollout the export of the previous hub code
   refuses to run against the new schema, whose new tables its rules do not know - as with every new table.

A restore from several export files keeps only the newest version of each row in its merge; the older versions are in
the export as `row_history` rows and are restored with it.

## 7. The data volume

- `AGENT_HUB_DATA_VOLUME_DIR=<a directory on the file system of the database>`: the job `storage.textfile` adds
  `agent_hub_data_volume_size_bytes`, `…_free_bytes` and `…_used_ratio` to `agent_hub.prom`.
  The hub runs beside
  PostgreSQL, not in it: mount any directory of the database's file system read-only into the hub's container (for
  example the parent of the data directory) and name that mount.
  Without the setting the three lines are left out.
- Alert `agent-hub-data-volume-warning` (warning, 10 min): above 80 % used.
  Look at `agent_hub_table_bytes`; the usual
  cause is `context_chunk` (its archive `context_chunk_removed` is dropped since 2026-12-14, section 8).
  The job `storage.context_retention`
  removes the checkpoints of tasks closed 30 days ago, as before: their chunks are deleted and the space is reused by
  the table, their metadata moves to `context_object_removed`; a shorter window is no answer to this alert without a
  decision of the owner.
  Grow
  the volume (section 6) or free space outside the database.
- Alert `agent-hub-data-volume-critical` (critical, 5 min): above 90 % used.
  PostgreSQL stops at 100 %.
  Free space now:
  docker build caches of the host, or grow the volume.
  Rows that left a live table are reused by that table, the
  files do not shrink: `storage-reclaim --plain` (section 4) needs no extra room; `VACUUM FULL` needs room for the copy.
- The checkpoint table is vacuumed after fixed dead-row thresholds (section 1, ADR-111 addendum of 2026-12-08).
  Whether
  autovacuum keeps up:
  `SELECT relname, n_dead_tup, last_autovacuum FROM pg_stat_all_tables WHERE relid IN ('hub.context_chunk'::regclass,
  (SELECT reltoastrelid FROM pg_class WHERE oid = 'hub.context_chunk'::regclass));`
- `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES` (32 MiB) bounds one checkpoint.
  A runner keeps the limit a refusal named for that
  session and does not send its larger checkpoints again (log line `upload_skipped`) until it restarts: after raising
  the limit at the hub, restart the runners, or those sessions' larger checkpoints stay local.

## 8. The archives dropped on 2026-12-14

The owner's decision of 2026-12-14 ([E-66](../KONZEPT.md#e-66) amendment, [ADR-111 addendum 2026-12-14](../adr/111-bounded-hub-storage.md#addendum-2026-12-14-what-nothing-reads-is-deleted)) deletes what nothing reads and nothing needs.
Hub migration `20261214104832_drop_unneeded_archives` drops `context_chunk_removed`, `attachment_chunk_removed`, `outbox_receipt_removed`, `metric_sample_removed`, `metric_rollup_removed` and `request_nonce_removed` with their triggers and trigger functions.
`context_object_removed` and `attachment_object_removed` stay.
The migration deletes three classes beyond the reasons given for it: the chunks of every removed checkpoint, including the last checkpoint of a session, the archived `dfx_key_state` receipts and the raw samples that reach no rollup (ADR-111 addendum 2026-12-14).
Whether these three classes go is open: the owner asked on 2026-12-14 to examine first why they are deleted and whether that is sensible („erst tiefer untersuchen, warum werden die gelöscht und ist das sinnvoll?“); until the owner decides, the migration does not go to production.

- No step beyond the release: the hub stops only for the normal migration of the release (`agent-hub migrate`), and the migration takes the lock of each of the six live tables only for its catalog change.
- No `VACUUM FULL` and no `storage-reclaim` is needed for these tables: `DROP TABLE` gives their files back to the file system at the commit.
- Check after the migration, as the owner or writer role: `SELECT to_regclass('hub.context_chunk_removed'), to_regclass('hub.request_nonce_removed');` names neither (both NULL), and `SELECT pg_size_pretty(pg_database_size(current_database()));` is about 61 GB instead of about 110 GB (measured 2026-12-14).
- The next `pg_dump` is correspondingly smaller (the archives were about 45 of the about 69 GiB of the dump); note the measured size in the release record.
- From then on the retention of these tables deletes without a copy, each with its number unchanged (section 1): they do not grow again.

Export and restore: an export no longer carries these archives.
An export file written right before this migration restores into a hub after it: `agent-hub restore` skips the rows of the dropped archives and prints `skipped <table> <rows>` per table before `restored <rows>` ([export-restore.md](export-restore.md) §3).
This holds only when the file's schema differs from the target's by exactly this migration; any other difference is `failed schema` (`agent_hub.backup.restore._check_schema`).
