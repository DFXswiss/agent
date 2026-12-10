# Runbook: hub storage

Scope: the storage bounds of the hub ([ADR-111](../adr/111-bounded-hub-storage.md), HOT-37 parts 1 and 2), the
one-time cleanup of what was stored before them, giving the space back to the file system and the growth alert.
Commands run on the hub device with the hub's environment (`AGENT_HUB_*`), like `agent-hub migrate`.

## 1. What bounds what

| Data | Bound | Where |
|---|---|---|
| Context checkpoints | the transcript (without Claude Code's `file-history`), a git reference and only what git does not hold; at most `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES` (32 MiB) each; `AGENT_HUB_CONTEXT_KEEP` (1) per task; a closed task's after `AGENT_HUB_CONTEXT_CLOSED_DAYS` (30) days; the space of what went is reused once vacuum cleans the index, at about 2 % dead pages of the TOAST (vacuum after fixed dead-row thresholds, migration `0107_context_chunk_autovacuum`) | the guest's export; the runner before sealing; the commit; job `storage.context_retention` (hourly); autovacuum |
| Logs of test runs and work VM jobs | `AGENT_HUB_LOG_KEEP` (500) per task; a closed task's after `AGENT_HUB_CONTEXT_CLOSED_DAYS` (30) days | the commit; job `storage.context_retention` (hourly) |
| Terminal recording (`session.terminal`) | none (rule E-46): the hub refuses the kind; every stored event goes | `storage-cleanup --phase terminal` once (section 3), `hub.prune_terminal` |
| Tool, file and run events | `input`, `result_summary`, `patch` at most 8192 characters; `workvm.run` output head and tail (8192), the whole output in its log | the runner before sealing |
| Outbox receipts | an hour, below the device's position | job `outbox.prune_receipts` (10 min) |
| Raw metric samples | 7 hours (rollups 90 days) | the rollup pass (5 min) |
| Every other table | its named bound | `agent_hub.storage.bounds`, checked by `test_bounds.py` |

## 2. Rollout

1. Migrate the hub (`agent-hub migrate`: migration `0051_storage_bounds`, no lock on the event table) and start the
   release. The jobs start to bound what is new and work through the backlog of receipts and samples in small steps;
   nothing deletes terminal events until the cleanup of section 3 runs. Check first that the migration is in place:
   `SELECT to_regclass('hub.event_pruned'), to_regprocedure('hub.prune_terminal(uuid,bigint[],timestamptz)');`
   names both (neither NULL).
2. Update the runners (the caps of tool, file and run outputs; runner migration `0043_git_tree` came with part 1).
3. Run the cleanup (section 3) and give the space back (section 4).
4. Set `AGENT_HUB_TEXTFILE_DIR` to the textfile directory of the hub host's node_exporter (section 5).

## 3. One-time cleanup of the backlog

```sh
agent-hub storage-cleanup --kinds                  # every phase with the hub's settings
agent-hub storage-cleanup --closed-days 1 --kinds  # checkpoints and logs of tasks closed a day ago
agent-hub storage-cleanup --phase terminal         # one phase (repeatable): contexts, terminal, receipts, samples
agent-hub storage-cleanup --phase browser          # prepared, never in a default run: the browser's pictures
```

- `--phase browser` removes every stored `browser.action` event - the platform browser's record, a JPEG of the page
  per action (ADR-085) - through `hub.prune_browser`, accounted for in `event_pruned` like the terminal events. The
  owner has not decided on these pictures: run it only on that decision. New actions keep arriving.

- Runs beside the live hub as its writer role; every object, terminal batch and row batch is deleted in its own short
  transaction, with a pause of `--pause-ms` (default 50) after every batch of `--batch` (default 2000). Stop it at any
  time (Ctrl-C) and start it again: it finds its remaining work anew.
- A task closed earlier than `--closed-days` (default `AGENT_HUB_CONTEXT_CLOSED_DAYS`, 30) loses the original
  conversation and its logs: a prompt to it starts a new main session that reads the task's messages (ADR-072 §7,
  `context_missing`); its repositories are where it left them on GitHub.
- Output, one JSON line each: `{"before": {database, tables, kinds}}`, one `{"phase", "removed", "bytes", "seconds"}`
  per phase, `{"after": …}`. Keep the lines in the incident or change record: they are the measurement.
- Exit codes: 0 done, 2 configuration error, 3 database not reachable.
- After `--phase terminal`, as the owner or writer role: `SELECT count(*) FROM hub.event WHERE kind =
  'session.terminal';` is 0, and every scope still adds up -
  `SELECT h.scope_id FROM hub.scope_head h LEFT JOIN hub.event_pruned p USING (scope_id) WHERE h.seq <> (SELECT
  count(*) FROM hub.event e WHERE e.scope_id = h.scope_id) + COALESCE(p.events, 0);` returns no row. A restore check of
  an export (`agent-hub restore` into an empty database) verifies the same with the XOR of the seqs.
- The deletion cannot be undone: only a backup taken before it still holds the recordings. Remove those backups too
  when their retention allows, so that no copy of the recordings is kept (rule E-46).
- The database file does not shrink yet: the freed space is reused by new rows (autovacuum).

## 4. Giving the space back

```sh
AGENT_HUB_OWNER_DATABASE=… agent-hub storage-reclaim                  # VACUUM (FULL, ANALYZE), table by table
AGENT_HUB_OWNER_DATABASE=… agent-hub storage-reclaim --table event    # one table (repeatable)
AGENT_HUB_OWNER_DATABASE=… agent-hub storage-reclaim --plain          # without FULL: no exclusive lock
```

- Tables, small first after the cleanup: `outbox_receipt`, `metric_sample`, `context_object`, `context_chunk`, `event`.
- As the owner role only (like `migrate`), at a quiet time. `VACUUM FULL` writes the live rows of a table into a new
  file before it drops the old one: the disk needs free space of the size of the live rows of that table (measure with
  the `after` line of the cleanup). Without that room, reclaim the small tables first (they free the room for the
  next), or use `--plain` (the space is then reused by the table, not given back).
- It holds an `ACCESS EXCLUSIVE` lock on one table while it copies - about a minute per GB left. Readers and writers
  of that table wait, and each waiting request holds a connection of the hub's pool; for `event` the live view of the
  browsers pauses. A table of a few GB pauses the hub for minutes; device pushes and checkpoint uploads are retried by
  the runner.
- **`context_chunk` holds tens of GB** (43 GB of live chunks on 2026-12-08, ADR-111 addendum): its `VACUUM FULL`
  takes 40 minutes or more, in which the restore downloads wait too and the waiting requests can use up the pool and
  stall the whole hub. Run `--table context_chunk` only in a maintenance window with the hub stopped, or use `--plain`.
- Each table's lock is awaited at most `--lock-timeout-ms` (default 5000): a busy table is skipped, reported as
  `{"table", "skipped": "lock_timeout"}` and the command exits 1 - run it again for that table.
- One JSON line per table: `{"table", "before", "after", "seconds"}` in bytes with indexes and TOAST.
- Why not `pg_repack`: ADR-111 §1.

## 5. The growth alert

- `AGENT_HUB_TEXTFILE_DIR=<the node_exporter textfile directory>`: the job `storage.textfile` writes `agent_hub.prom`
  every minute (database and table sizes, active tasks, `agent_hub_database_bytes_per_active_task`). The hub user
  needs write access to that directory.
- Alert `agent-hub-database-per-task` (warning, 30 min): above 50 MiB per active task. Look at `agent_hub_table_bytes`:
  the table that grew has lost its bound (`agent_hub.storage.bounds`). Run the cleanup for its phase.
