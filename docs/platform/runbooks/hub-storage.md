# Runbook: hub storage

Scope: the storage bounds of the context checkpoints ([ADR-111](../adr/111-bounded-hub-storage.md), HOT-37), the
one-time cleanup of what was stored before them and giving the space back to the file system. Commands run on the hub
device with the hub's environment (`AGENT_HUB_*`), like `agent-hub migrate`.

## 1. What bounds what

| Data | Bound | Where |
|---|---|---|
| Context checkpoints | the transcript, a git reference and only what git does not hold; `AGENT_HUB_CONTEXT_KEEP` (3) per task; a closed task's after `AGENT_HUB_CONTEXT_CLOSED_DAYS` (30) days | the runner before sealing; the commit; job `storage.context_retention` (hourly) |

## 2. Rollout

1. No hub migration. Start the hub of the release: the job `storage.context_retention` deletes the checkpoints of
   tasks closed more than 30 days ago, one object per transaction.
2. Update the runners: from their next checkpoint on, a checkpoint leaves out every file of the pushed commit it knows
   (runner migration `0043_git_tree`, applied by the runner at its start). A checkpoint of a session whose workspace
   equals its pushed commit holds the transcript and the reference only; the log line `runner.contexts
   checkpoint_taken` names `workspace_bytes` (before) and `stored_bytes` (after). Older full checkpoints of a task go
   with its next commits (at most `AGENT_HUB_CONTEXT_KEEP` per task).
3. Run the cleanup (section 3) and give the space back (section 4).

## 3. One-time cleanup of the backlog

```sh
agent-hub storage-cleanup --kinds                  # checkpoints beyond KEEP, and those of tasks closed 30 days ago
agent-hub storage-cleanup --closed-days 3 --kinds  # free space sooner: tasks closed three days ago
```

- Runs beside the live hub as its writer role; every checkpoint is deleted (with its chunks) in its own short
  transaction, with a pause of `--pause-ms` (default 50) after every batch of `--batch` (default 2000) objects. Stop it
  at any time (Ctrl-C) and start it again: it finds its remaining work anew.
- A task closed earlier than `--closed-days` loses the original conversation: a prompt to it starts a new main session
  that reads the task's messages (ADR-072 §7, `context_missing`); its repositories are where it left them on GitHub.
- Output, one JSON line each: `{"before": {database, tables, kinds}}`, `{"phase": "contexts", "removed", "bytes",
  "seconds"}`, `{"after": …}`. Keep the lines in the incident or change record: they are the measurement.
- Exit codes: 0 done, 2 configuration error, 3 database not reachable.
- The database file does not shrink yet: the freed space is reused by new rows (autovacuum).

## 4. Giving the space back

```sh
AGENT_HUB_OWNER_DATABASE=… agent-hub storage-reclaim                        # VACUUM (FULL, ANALYZE), table by table
AGENT_HUB_OWNER_DATABASE=… agent-hub storage-reclaim --table context_chunk  # one table (repeatable)
AGENT_HUB_OWNER_DATABASE=… agent-hub storage-reclaim --plain                # without FULL: no exclusive lock
```

- As the owner role only (like `migrate`), at a quiet time. `VACUUM FULL` writes the live rows of a table into a new
  file before it drops the old one: the disk needs free space of the size of the live rows of that table (measure with
  the `after` line of the cleanup). Without that room, use `--plain` (the space is then reused by the table, not given
  back) and free disk space first.
- It holds an exclusive lock on one table while it copies - about a minute per GB of checkpoints left. Writers of that
  table wait (checkpoint uploads are retried by the runner).
- Each table's lock is awaited at most `--lock-timeout-ms` (default 5000): a busy table is skipped, reported as
  `{"table", "skipped": "lock_timeout"}` and the command exits 1 - run it again for that table.
- One JSON line per table: `{"table", "before", "after", "seconds"}` in bytes with indexes and TOAST.
- Why not `pg_repack`: ADR-111 §1.
