# Runbook: hub storage

Scope: the storage bounds of the hub ([ADR-111](../adr/111-bounded-hub-storage.md), HOT-37 parts 1 and 2), the
one-time cleanup of what was stored before them, giving the space back to the file system and the growth alert.
Since 2026-12-15 it also covers the one-time removal of the legacy read rows of the audit behind a signed anchor (section 9).
Commands run on the hub device with the hub's environment (`AGENT_HUB_*`), like `agent-hub migrate`.

Since rule [E-66](../KONZEPT.md#e-66) (2026-12-08, ADR-111 §7) the hub does not delete what it received of its own accord: the bounds
below bound the **live** tables, what readers load.
What leaves a live table moves into its archive
`hub.<table>_removed` (migration `20261210092541_removed_archives`), and every other delete or overwrite is kept in
`hub.row_history` (migration `20261210092540_row_history`).
Since decision B of 2026-12-14 (`20261214164822_narrow_archives`, `agent_hub.storage.history.ARCHIVED_WHEN` and `NOT_ARCHIVED`) the chunks of a checkpoint a newer complete checkpoint of its session supersedes, outbox receipts, request nonces and raw samples the rollup of their bucket took in are deleted without a copy.
Since the owner's decision of 2026-12-15 the class `event-contents-2026-12` (section 3) deletes, by hand, the stored
tool, operation result, run and file events of before 2026-12-14 above 8192 sealed bytes, each leaving a placeholder in
`hub.event_removed`.
Since the owner's decision of 2026-12-15 (ADR-111, second addendum 2026-12-15) the operator may also delete by hand, by class, the live checkpoints above 32 MiB sealed before 2026-12-11 and the logs taken before 2026-12-13 of tasks no session works on, with their archived chunks (section 3).
The database therefore grows; section 6 says how to size the disk.

## 1. What bounds what

- Data: Context checkpoints
  - Bound of the live table: the transcript (without Claude Code's `file-history`) and a git reference, no workspace - the hub stores no copies of code (rule E-67, ADR-072 addendum 2026-12-12; checkpoints sealed before still hold what git did not hold and stay until a newer one of their task replaces them, E-66); at most `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES` (32 MiB) each;
    `AGENT_HUB_CONTEXT_KEEP` (1) per task; a closed task's after `AGENT_HUB_CONTEXT_CLOSED_DAYS` (30) days; the space of what went is reused once vacuum cleans the index, at about 2 % dead pages of the TOAST (vacuum after fixed dead-row thresholds, migration `0107_context_chunk_autovacuum`)
  - Where: the guest's export; the runner before sealing; the commit; job `storage.context_retention` (hourly); autovacuum.
    By hand: `checkpoint-oversized`, `checkpoint-oversized-idle` and `checkpoint-oversized-archive` (section 3) delete the checkpoints above 32 MiB sealed before 2026-12-11, also those of an idle task, which no newer checkpoint replaces.
  - What is kept: `context_object_removed`, `context_chunk_removed`
    Since decision B `context_object_removed` keeps every removed object and `context_chunk_removed` only the chunks of the last checkpoint of each session, not those of a checkpoint a newer complete checkpoint of its session supersedes.
    Since [ADR-3022](../adr/3022-what-the-hub-stops-keeping.md) `context_chunk_removed` keeps them 72 hours: job `storage.context_archive`, every 10 minutes, at most 200 chunks a pass.
- Data: Logs of test runs and work VM jobs
  - Bound of the live table: no new log is stored since 2026-12-12 (ADR-080 addendum of 2026-12-12: the hub takes no object of kind `log`), so `AGENT_HUB_LOG_KEEP`, `AGENT_HUB_LOG_ORG_BYTES` and `AGENT_HUB_LOG_MAX_OBJECT_BYTES` bound nothing;
    the logs stored before go a closed task's `AGENT_HUB_CONTEXT_CLOSED_DAYS` (30) days after it closed
  - Where: job `storage.context_retention` (hourly); the commit no longer prunes logs (no log is stored since 2026-12-12).
    By hand: `log-stored` and `log-archive` (section 3) delete the logs taken before 2026-12-13 of every task no session works on, also of an idle one.
  - What is kept: `context_object_removed`, `context_chunk_removed`
- Data: Terminal recording (`session.terminal`)
  - Bound of the live table: none (rule E-46): the hub refuses the kind; every stored event goes
  - Where: `storage-cleanup --apply --class terminal` (section 3), `hub.prune_terminal`
  - What is kept: nothing: a recorded exception to E-66 until the owner decides between E-46 and E-66
- Data: Hook and read records of a session (`session.hook`, `platform.read`)
  - Bound of the live table: 14 days after the hub stored them ([ADR-3022](../adr/3022-what-the-hub-stops-keeping.md))
  - Where: job `storage.event_retention` (every minute, at most 2,000 events a pass, only events the audit job counted), `hub.prune_expired_events`
  - What is kept: the counts in `event_pruned`, and in the audit `hook.denied` (a tool call refused before it ran: tool and rule number, not the reason text) and `read.session.<tool>`
- Data: Commands and states of work VMs (`workvm.run`, `workvm.state`)
  - Bound of the live table: no new one is stored ([ADR-3022](../adr/3022-what-the-hub-stops-keeping.md))
  - Where: the runner writes none; the hub acknowledges those of an older runner and stores none
  - What is kept: the events stored before, until it is decided whether they go
- Data: Tool, file and run events
  - Bound of the live table: `input`, `result_summary` and `input_summary` at most 8192 characters; a `session.file` holds no patch since the owner decision of 2026-12-12 (ADR-025 addendum);
    `workvm.run` and `test.run` no output and only the command's program name (with its size, SHA-256 and line count) since the owner decision of 2026-12-12 (before: the output's head and tail, 8192), the whole output in its log
  - Where: the runner before sealing
  - What is kept: the events (append-only)
  - Removed by the owner's decision of 2026-12-15: the events of before 2026-12-14 above 8192 sealed bytes, by the class
    `event-contents-2026-12` after the owner's dry-run decision (section 3); each leaves a placeholder in
    `hub.event_removed`
- Data: Outbox receipts
  - Bound of the live table: an hour, below the device's position
  - Where: job `outbox.prune_receipts` (10 min)
  - What is kept: nothing since decision B (no copy trigger); `outbox_receipt_removed` holds the receipts archived before (on production those since `20261215011719_empty_six_archives` emptied it on 2026-12-15, #1256, section 8) until the class `receipt-archive` removes them
- Data: Request nonces
  - Bound of the live table: 600 s (the replay window), plus up to the 60 s of the job's interval
  - Where: job `request_nonce.purge`; an insert of the same key and nonce past the window replaces its own row
  - What is kept: nothing since decision B (no copy trigger); `request_nonce_removed` holds the nonces archived before (on production those since `20261215011719_empty_six_archives` emptied it on 2026-12-15, #1256, section 8) until the class `nonce-archive` removes them
- Data: Raw metric samples
  - Bound of the live table: 7 hours (rollups 90 days)
  - Where: the rollup pass (5 min)
  - What is kept: `metric_sample_removed`, `metric_rollup_removed`
    Since decision B `metric_sample_removed` keeps only the samples no rollup took in (a work VM that did not run, a sample received after its rollup's `received_through`, a bucket without a rollup or with one written before that column), for 90 days (class `sample-unrolled-expired`), and `metric_rollup_removed` every rollup.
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
sealed before stay (rule E-66) until a newer one of their task moves them into the archive under section 1.
The classes `checkpoint-oversized` and `checkpoint-oversized-idle` remove, by hand, live checkpoints above 32 MiB sealed before 2026-12-11 of tasks no session works on (owner decision of 2026-12-15, section 3).
No other class of `storage-cleanup` (section 3) touches a live checkpoint; `checkpoint-superseded` takes archived chunks of a
checkpoint superseded within its session only, and the newest checkpoint of each session always stays.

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

## 3. Cleanup of what is no real data: dry run, owner's decision, apply

Every cleanup of this section is the owner's decision and is run by a person, which rule [E-66](../KONZEPT.md#e-66) allows: the command
measures by default and removes only the classes the owner approved, by name.

```sh
agent-hub storage-cleanup --measure                       # the read-only figures for the decision (writer role)
agent-hub storage-cleanup --kinds                         # dry run of every class (writer role): removes nothing
agent-hub storage-cleanup --class nonce-archive           # dry run of one class (repeatable)
AGENT_HUB_OWNER_DATABASE=… agent-hub storage-cleanup --apply --class nonce-archive --class receipt-archive
```

1. Run `--measure` and the dry run; keep both outputs in the change record.
2. Give the owner the dry run's line of each class - `{"class", "table", "rows", "bytes", "reason"}` - and ask for a
   decision per class.
   `bytes` is the stored size of the rows (`pg_column_size` of each column, TOAST at its stored size), the space a
   later `storage-reclaim` can give back.
3. Run `--apply` with exactly the approved classes.
   Without `--class` it is refused (exit 2): there is no default set.
4. Run the dry run again: every applied class reports 0 rows (the classes are idempotent).
5. Give the space back (section 4).

The archive classes follow the owner's decision of 2026-12-14, which replaces the full drop of the archives by #1133
(retired by #1182; section 8).
Delete: checkpoint chunks superseded within the same session, outbox receipts including `dfx_key_state`, request
nonces, metric samples that have a rollup.
Keep: the last checkpoint of each session, attachments, rollups, metric samples without a rollup for 90 days.
Pull request #1182 (task 01a2739a) retired the drop and restored the archives (`20261214151831_restore_archives`);
migration `20261214164822_narrow_archives` applies the same rule to the rows the hub removes from then on.
They are not copied into the archives (section 1).
The classes here clean the rows that already sit in the archives, by hand, after the owner's dry-run decision.
An archive class works on whichever schema the hub has: where a table it reads does not exist (a hub on which the
drop ran before `20261214151831_restore_archives`), it reports 0 rows and its line names the missing table
(`"blocked"`).
No class deletes attachments, rollups or `context_object_removed`.
Only the classes of the stored legacy (below) delete live objects: checkpoints above 32 MiB sealed before 2026-12-11 and logs taken before 2026-12-13, of tasks no session works on.

The classes (`agent_hub.storage.classes`, in the order an apply takes them):

- `checkpoint-superseded` (`context_chunk_removed`, reads `context_object_removed`): the chunks of an archived complete
  context checkpoint that a newer complete context checkpoint of the same session supersedes, live or archived.
  The newest checkpoint of each session always stays, and the object's row in `context_object_removed` stays.
  The owner's wording is "superseded within the same session", so the class sets no further condition: it also takes
  a checkpoint sealed before 2026-12-12 (which held a workspace) and one of another conversation within the session
  (after `/clear` or a resume under a new ID).
- `receipt-archive` (`outbox_receipt_removed`): every archived outbox receipt, `dfx_key_state` included.
- `nonce-archive` (`request_nonce_removed`): every archived request nonce; the replay check reads only the live table.
- `sample-archive` (`metric_sample_removed`): archived raw samples that the rollup of their 5-minute bucket took in: the
  rollup that was live when the sample was pruned - the first rollup of the bucket archived at or after the sample
  (where `metric_rollup_removed` exists), else the live one -, the sample counts for a rollup (a stopped work VM's does
  not) and was received no later than that rollup's `received_through` (the newest receipt the rollup pass took in
  under its late-commit bound, migration `20261214164822_narrow_archives`).
  A rollup built after the sample was pruned never took it in, and the class leaves it out: its `received_through` is
  later than the sample's `removed_at` less the late-commit bound (300 s), also for a later rollup of the same bucket
  after the first was pruned at 90 days.
  Only a sample that counts touches its bucket for the rollup pass (#1279), so a rollup built after the prune always
  took in a counted sample received after that bound.
  A pass starts at the time of a statement it runs once it holds the cursor's lock (#1279), later than the cursor the
  pass before it left, whatever order the passes got the lock in, so its own cap on `received_through` is later than
  that bound as well.
  A rollup written before that column has none and counts as not known: its samples are not in this class.
- `sample-unrolled-expired` (`metric_sample_removed`): archived raw samples no rollup took in, taken more than 90 days
  ago.
  No rollup took in means as `sample-archive` knows it: archived samples whose rollup predates `received_through` stay
  up to 90 days.
  The owner's "metric samples without a rollup for 90 days" is read as a retention: such a sample is kept 90 days,
  then it goes.
- `history-queue-jitter` (`row_history`): versions of `device_vm_queue` that changed only the entries' `since`, by less
  than a second (the two clocks of a runner before task 01a2699c).
- `history-capacity-measured` (`row_history`): versions of `device.capacity` that changed only `vm_memory_used_mib` and
  `vm_slots_free`.
- `browser-pictures` (`event`): every stored `browser.action` event through `hub.prune_browser`, accounted for in
  `event_pruned`.
  The entries had a JPEG of the page until 2026-12-12 and are text only since (ADR-085 amendment); the hub cannot
  tell the sealed entries apart, so the class removes the text record too.
  Done on production as the phase `browser` on 2026-12-12: all 19,155 stored `browser.action` events (1.13 GB); for
  DEV and STG no run is recorded.
  Still stored: the pictures of the checks for humans in the `verify` responses written before 2026-12-12 (sealed rows
  of `hub.device_response`, not cleaned, E-66) and the pictures inside the context checkpoints stored before that day
  (ADR-072 addendum).
- `terminal` (`event`): every stored `session.terminal` event through `hub.prune_terminal` (rule E-46, ADR-111 §2).
- `event-contents-2026-12` (`event`, the owner's decision of 2026-12-15, ADR-111 addendum 2026-12-15 on event contents): every stored
  `session.tool`, `operation.result`, `workvm.run` and `session.file` event the hub stored before 2026-12-14 00:00 UTC
  whose sealed content is larger than 8192 bytes, of every task (running ones too), through
  `hub.prune_event_contents`, accounted for in `event_pruned`.
  `session.tool` and `session.file` go only at or below the audit job's cover; one above it stays until a later run.
  Each removed event leaves a placeholder in `hub.event_removed`, which the chat shows as „Eintrag entfernt (Aufräumen
  2026-12)“ where the event stood.
  Its dry-run line adds `"kinds": {"<kind>": [rows, sealed bytes]}`; the sealed bytes are what its apply reports.
  Expected on production: about 8.5 GB (the owner's extrapolation).

The classes of the stored legacy follow the owner's decision of 2026-12-15 (ADR-111, second addendum 2026-12-15).
A live class moves what it removes into the archives through the copy triggers, so name its archive class with it; an apply takes the live classes first:

- `checkpoint-oversized` (`context_object`): a live complete context checkpoint above 32 MiB of a closed or failed task, with its chunks; a reopened task starts from its messages (`context_missing`).
- `checkpoint-oversized-idle` (`context_object`): the same for an idle task; its next prompt starts from the task's messages.
- `log-stored` (`context_object`): a stored complete log of a closed, failed or idle task; the run's event stays.
  The class `event-contents-2026-12` removes a `workvm.run` event stored before 2026-12-14 above 8192 sealed bytes and leaves its placeholder in `hub.event_removed`; `test.run` events stay.
- `checkpoint-oversized-archive` (`context_chunk_removed`): the archived chunks of a context checkpoint above 32 MiB; the object's row stays.
- `log-archive` (`context_chunk_removed`): the archived chunks of a log; the object's row stays.

The checkpoint classes take only checkpoints sealed (`completed_at`) before 2026-12-11T00:00Z, the log classes only logs taken (`created_at`) before 2026-12-13T00:00Z; a later one stays, whatever bound the hub runs with.

A live class removes one object per transaction, like the job `storage.context_retention`, and repeats its condition in the delete under a share lock on the task's row: a task reopened meanwhile keeps its object, and a task row another transaction holds longer than `--lock-timeout-ms` skips the class (`"skipped": "lock_timeout"`, exit 1, run it again).
Its line counts objects; `bytes` is the stored size of each object's row and its chunks.
Then give the space back with `storage-reclaim --table context_chunk --table context_chunk_removed` (section 4).

The former `--phase terminal` and `--phase browser` name the classes `terminal` and `browser-pictures`; without
`--apply` they are a dry run too.

**Which history version stays.**
A `row_history` row holds the old values of the columns an update changed; the value of a column at a moment is the old
value of the next newer row that holds the column.
A history class removes a version only when it holds that one column alone and differs from the next newer kept version
of the same row by the ignored fields only; of a run of such versions the newest stays, so every moment keeps a value
that differs from the real one by the ignored fields alone, and a second run finds nothing.

How it runs:

- The dry run and `--measure` run beside the live hub as its writer role and read only.
  `--measure` and the
  archive and history classes read whole tables (the chunk tables without their TOAST): run them at a quiet time.
- `--apply` runs as the owner (`AGENT_HUB_OWNER_DATABASE`, like `migrate`), in batches of at most `--batch` rows
  (default 2000; `checkpoint-superseded` at most 20 chunk rows of up to 2 MB), each its own transaction, with a pause
  of `--pause-ms` (default 50) after every full batch.
  Stop it at any time (Ctrl-C) and start it again: it finds its remaining work anew.
- The archives and `row_history` refuse every change, also for the owner (trigger `<table>_no_change`, ENABLE ALWAYS).
  A batch on them is one transaction: `ALTER TABLE … DISABLE TRIGGER <table>_no_change`, the delete, `ALTER TABLE …
  ENABLE ALWAYS TRIGGER <table>_no_change`, commit; an archive without that trigger is deleted from directly.
  A failing batch rolls the whole transaction back, the disabling
  included; after every batch the command reads the trigger's state and stops with `TriggerNotRestored` (after enabling
  it always again) if it is anything but enabled always.
  Check it yourself after a run:
  `SELECT tgrelid::regclass, tgname, tgenabled FROM pg_trigger WHERE tgname LIKE '%\_no\_change';` - every row `A`.
- Lock: the `ALTER TABLE` holds a SHARE ROW EXCLUSIVE lock on that table until the batch commits.
  Meanwhile the hub's own moves into that archive wait (for `context_chunk_removed`: the commit of a new checkpoint,
  which moves the old one), and for `row_history` every update of a table with a kept history.
  A batch waits for the lock at most
  `--lock-timeout-ms` (default 2000); a busy table is skipped and reported as `{"class", "table", "skipped":
  "lock_timeout"}`, the command exits 1 - run it again for that class.
- Measured on a production-sized synthetic copy (task 01a2699c: 51,500 archived chunks of 1-1.5 MiB, 62 GB; 1 M
  nonces, 0.5 M receipts, 1 M samples, 0.58 M history versions), with a writer into the cleaned table every 50 ms.
  Removing 45,000 superseded chunks (59 GB) took 247 s; a batch of 20 held the lock 48 ms on average (p99 170 ms, at
  most 1.3 s), and the writer waited 18 ms on average (p99 104 ms, at most 1.3 s).
  Every other class held it at most 12 ms on average a batch (p99 at most 36 ms).
  The wait of the hub's writers for such a batch (up to 1.3 s above) is open as a place under rule [E-87](../KONZEPT.md#e-87) until the owner decides or its repair is merged ([ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) sections 6 and 9).
- Before a class removes anything it reads all of its keys once (one scan, about as long as its dry run: 11 s for
  the chunks above, 19 s for the queue versions); then only the deletes hold the lock.
- Output, one JSON line each: `{"before": {database, tables, kinds}}`, then per class the dry run's
  `{"class", "table", "rows", "bytes", "reason"}` or the apply's `{"class", "table", "removed", "bytes", "seconds"}`,
  and after an apply `{"after": …}`.
  The three event classes report in an apply the sealed bytes `event_pruned` counts.
  Keep the lines in the incident or change record: they are the measurement.
- Exit codes: 0 done, 1 a class skipped for its lock, 2 configuration error (also `--apply` without `--class`, or with
  `--measure`), 3 database not reachable.
- After `--apply --class terminal`, as the owner or writer role: `SELECT count(*) FROM hub.event WHERE kind =
  'session.terminal';` is 0, and every scope still adds up -
  `SELECT h.scope_id FROM hub.scope_head h LEFT JOIN hub.event_pruned p USING (scope_id) WHERE h.seq <> (SELECT
  count(*) FROM hub.event e WHERE e.scope_id = h.scope_id) + COALESCE(p.events, 0);` returns no row.
  A restore check of
  an export (`agent-hub restore` into an empty database) verifies the same with the XOR of the seqs.
- After `--apply --class event-contents-2026-12`: `SELECT kind, count(*) FROM hub.event WHERE
  hub.event_contents_2026_12(kind, size, received_at) GROUP BY kind;` names only `session.tool` and `session.file`
  events above the audit job's cover (none once it caught up and the class ran again), the same scope check as above
  returns no row, and `SELECT kind, count(*), sum(size) FROM hub.event_removed GROUP BY kind;` equals the dry run's
  `kinds`.
- The deletion cannot be undone: only a backup taken before it still holds the rows.
  For the terminal recordings,
  remove those backups too when their retention allows, so that no copy of the recordings is kept (rule E-46).
- The database file does not shrink yet: the freed space is reused by new rows (autovacuum).

## 4. Giving the space back

```sh
AGENT_HUB_OWNER_DATABASE=… agent-hub storage-reclaim                  # VACUUM (FULL, ANALYZE), table by table
AGENT_HUB_OWNER_DATABASE=… agent-hub storage-reclaim --table event    # one table (repeatable)
AGENT_HUB_OWNER_DATABASE=… agent-hub storage-reclaim --plain          # without FULL: no exclusive lock
```

- Tables, small first after the cleanup: `outbox_receipt`, `metric_sample`, `context_object`, `context_chunk`, `event`.
  Since E-66 a live table gives back only the space of the rows the jobs moved to its archive; the database as a whole
  does not shrink, the archive holds the same rows.
  Since [ADR-3022](../adr/3022-what-the-hub-stops-keeping.md) that no longer holds for `context_chunk`: its archive empties after 72 hours, and `--table context_chunk_removed` gives that space back.
- After an applied class (section 3) name its table: `--table request_nonce_removed`, `outbox_receipt_removed`,
  `metric_sample_removed`, `row_history` or `context_chunk_removed` - never part of a default run; a table missing on
  the hub is reported as `{"table", "skipped": "missing"}`.
  The copy of `row_history` or `context_chunk_removed` blocks the hub's writes to it (every kept update, the moves of
  checkpoints): use `--plain`, or a maintenance window with the hub stopped.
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
  The wait of the hub's readers and writers for such a copy is open as a place under rule [E-87](../KONZEPT.md#e-87) until the owner decides or its repair is merged ([ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) sections 6 and 9).
- **`context_chunk` holds tens of GB** (43 GB of live chunks on 2026-12-08, ADR-111 addendum): its `VACUUM FULL`
  takes 40 minutes or more, in which the restore downloads wait too and the waiting requests can use up the pool and
  stall the whole hub.
  Run `--table context_chunk` only in a maintenance window with the hub stopped, or use `--plain`.
- Each table's lock is awaited at most `--lock-timeout-ms` (default 5000): a busy table is skipped, reported as
  `{"table", "skipped": "lock_timeout"}` and the command exits 1 - run it again for that table.
- Do not run it during a backup (`agent-hub export`, [export-restore.md](export-restore.md) §1a): the backup holds `ACCESS SHARE` on every exported table for its whole run, so the `VACUUM FULL` of every table waits its lock timeout and is skipped, and the hub's queries on that table queue behind each wait.
  `--plain` does not wait for these locks, but it frees no row that was deleted after the backup's snapshot began.
- One JSON line per table: `{"table", "before", "after", "seconds"}` in bytes with indexes and TOAST.
- After the tables, one `VACUUM (ONLY_DATABASE_STATS)` updates the database's frozen-ID bookkeeping, which each table's
  `VACUUM` leaves out (`SKIP_DATABASE_STATS`): it waits for an autovacuum worker doing the same, and its lock timeout
  is reported as `{"step": "database_stats", "skipped": "lock_timeout"}` without skipping a table or changing the exit
  code - nothing to do, the next `VACUUM` of the database makes up for it.
- Why not `pg_repack`: ADR-111 §1.

### The event table without the long lock

```sh
export AGENT_HUB_OWNER_DATABASE=… AGENT_HUB_DATA_VOLUME_DIR=…
agent-hub storage-swap              # copy, check and exchange hub.event beside the running hub
agent-hub storage-swap --check-old  # compare the exchanged table with the new one
agent-hub storage-swap --drop-old   # compare, then remove the exchanged table: only now the space is free
agent-hub storage-swap --abort      # remove what an interrupted run left
```

- It writes the same fresh copy as `VACUUM FULL`, but the hub reads and appends meanwhile (`agent_hub.storage.swap`).
- **Left out of the copy** is what the retention `hub.prune_events_onward` removes up to one place in the order the events were stored ([ADR-3022](../adr/3022-what-the-hub-stops-keeping.md)).
  The exchange moves the retention's place `hub.event_expiry_cursor` there and books these events in `hub.event_pruned`, all in one transaction.
  The command has no rule of its own; **without that place in the database it leaves out nothing**, so the table shrinks only by the space it does not use.
  `rows` and `swapped` name their number as `left_out`; the exchanged table still holds them until `--drop-old`, which removes them for good.
- **Room:** up to the size of `hub.event` with its indexes, until `--drop-old`.
  The command measures the free space of `AGENT_HUB_DATA_VOLUME_DIR`, a directory on the volume of the database (section 7), and starts only when that size and 10 GiB are free.
  Without the variable, or when the directory cannot be measured, it does not start (exit 2).
- **Run it at a quiet time, after the nightly backup, and run `--drop-old` before the next one.**
  A dump of the whole database holds the second copy too, and a backup that runs during the exchange keeps its lock on `hub.event`, so the command gives up after its attempts.
  Run no `storage-cleanup --class` for events between the exchange and `--drop-old`: the comparison knows only the rules of the retention.
- **Load:** the copy competes with the hub for the disk, so after every piece of work it rests at least as long as the piece took, and long enough that the server writes at most `--megabytes-per-second` (default 16, log and indexes included).
  It also looks at the disk itself: while a tiny commit takes longer than 50 ms it does nothing more, for up to half a minute at a time.
  Without these limits it saturated the disk of the trial, and single appends took up to 16.7 s.
  `--pause-ms` adds a fixed rest after every batch; raise it, or lower the limit, when the monitoring shows slow requests during the copy.
- **Duration:** about 145 seconds per GB of `hub.event` with its indexes at the default limit (measured on 12 GB), so 40 GB take about 1 hour 40 minutes (estimated); waiting for a vacuum comes on top.
  This is computed from the trial; the steps `rows`, `index` and `check` show the progress of the real run.
- **Locks:** the table is locked twice for a moment: when the run begins, to note every later change, and for the exchange.
  A lock that is not granted within `--lock-timeout-ms` (default and maximum 150) is given up and asked for again a second later, up to `--attempts` times (default 60).
  An attempt takes at most twice that time, its work included, so no request of the hub, read or append, waits longer than 300 ms for it.
  An attempt first looks up to five seconds for a moment in which nobody uses the table, and takes the lock only if it has it at once; no request waits for that.
  Without such a moment it waits for the lock like everybody, within the same bound.
  The step `busy` names as `text` why an attempt ended, and the message of a run that gives up names the last reason.
  An attempt also ends when a read could miss an event in the new table, because it began before the last one was copied; the next attempt follows.
- **One run at a time:** a second `storage-swap`, and `--abort` or `--drop-old` beside a run, end at once (exit 1) and change nothing.
- **A vacuum of the table is awaited and never ended**, for up to `--vacuum-wait-minutes` (default 360).
  The finished copy and its log stay and follow the table; no request of the hub waits meanwhile.
  The step `vacuum` names the worker and how long the run has waited, once a minute.
- Before the exchange every row of the copy is compared with its row in `hub.event`, and every row that is missing must be one the rules name; a difference ends the run and leaves `hub.event` as it was.
- The output is one JSON line per step; `swapped` names as `waited` how long a request may have waited for the exchange, in seconds.
- **Exit 1** names the reason on stderr; `hub.event` is as it was and the copy is removed again.
  When the message goes on with `not removed`, for example because a backup still reads the table, it names what is left: the copy, its trigger and its log.
  Then run `--abort` as soon as that reader is gone, because the copy takes its space and every event is noted in the growing log until then.
  A process that was killed leaves them without a message: run `--abort` as well; it says `"removed":false` when nothing was left.
- **`--drop-old` cannot be undone, so it compares the two tables first** and refuses while they disagree (exit 1, the old table stays).
  Every event of the old table must be in the new one or be one the retention's rules name.
  In every scope the events of the new table and those booked as removed must be all positions from 1 to the newest.
  `compare` names the scopes, the events of both tables, `gone_by_rule`, and `newest_gone`, the scopes whose newest event is among these.
  Before it, open an old and a new task in the browser: both show their messages, and a new message arrives in a running task.
- After `swapped` the old table is only a second copy: new events are in `hub.event` alone, so never move it back.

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
  delete from them outside a class the owner approved (section 3).
  The exception is `context_chunk_removed`, which the hub itself keeps at 72 hours ([ADR-3022](../adr/3022-what-the-hub-stops-keeping.md)).
- Alert `agent-hub-database-growth` (warning, 1 h): `agent_hub_database_bytes` is more than **2 GiB** above its value
  24 hours earlier (two samples of the same series in Prometheus, no state in the hub).
  Basis of the figure, measured on 2026-12-14 on a hub after `20261214104832_drop_unneeded_archives` (ADR-111 addendum
  2026-12-14): the database was about 61 GB (110 GB before; `context_chunk` 28 GB, `event` 21 GB, `audit` 9.3 GB, the
  live receipts, samples and rollups below 2 GB together).
  Production keeps its archives (section 8); `20261214151831_restore_archives` of #1182 brings them back empty where
  the drop ran.
  What still grows depends on whether the hub has the archives.
  Without them (a hub on which the drop ran, before the restore fills the archives again), it is what grows with use: `event` (the conversations), `audit`, `row_history` (a few MB per device and
  busy session and day; the jitter of the VM start queue ended with the hub of task 01a2699c,
  `handlers_metrics.steady_entries`) and the small object metadata in `context_object_removed` and
  `attachment_object_removed`.
  The archive growth measured before 2026-12-14 - about 6-14 GB a day of superseded checkpoints in
  `context_chunk_removed` since 2026-12-10 - does not apply while that archive is dropped.
  No daily figure of `event`, `audit` and `row_history` is measured yet; 2 GiB a day is about 3 % of the database a
  day, far above what these tables took at their sizes of 2026-12-14, and a day above it means a table lost its bound.
  With the archives that #1182 restored, `20261214164822_narrow_archives` decides what they take from then on: measure
  again after that release (the `growth` line names each archive that exists).
  Expected (section 1): receipts and nonces nothing, the chunks of the last checkpoint of each session and the samples
  no rollup took in an estimated 0.1 to 1.1 GB a day (ADR-111 addendum B, **Expected**).
  Replace it by the measurement within the first two weeks after the release: the line `growth` of
  `storage-cleanup --measure` gives the rows and bytes each keep table took per day of the last 14 days, and
  `agent_hub_table_bytes` the day's growth of `event` and `audit`; set the threshold (`agent-platform.yaml`, refId C)
  to about twice the measured daily sum.
- When it fires: run `storage-cleanup --measure`, find the table of the `growth` line that took the day, then the cause
  (a live table without its bound in `agent_hub_table_bytes`, or a class of section 3 that grows again).

## 6. Growth under E-66 and sizing the disk

Under E-66 nothing the hub received is deleted, so the database grows, except for what [ADR-3022](../adr/3022-what-the-hub-stops-keeping.md) bounds: archived context chunks go after 72 hours, the events `session.hook` and `platform.read` after 14 days, and work VMs write no events.
The figures of this section were measured before that decision, so the checkpoint archive below now holds about three days of its daily growth, once the backlog of the first day is gone.
That is no fixed maximum: the job removes at most 28,800 chunks a day (200 per pass, 144 passes), so more than that a day, or a job that stands still, lets it grow.
The file keeps its largest size until `agent-hub storage-reclaim` gives the space back (section 4): size the disk for the peak, not for the three days.
The expected growth per table, each figure with
its basis (cadence in the code with file and line, the measurement of 1 December, the row size from the column list),
is the table of [ADR-111](../adr/111-bounded-hub-storage.md) §7.
In short: about 352 MB a day for receipts, raw
samples and (from day 90) rollups; the checkpoint archives at most about 19 GB a day (0.8 GB/h on 30 November,
smaller since, no figure since - the main risk until ADR-3022; a runner takes one checkpoint per main session at each end of a turn
and one per 600 s of work within a turn, counted from the prompt that opens the turn, so
`session.context_saved` rows of one session seconds apart at every turn's end mean a runner of a release before 2026-12-14); in `row_history` up to 2.9 MB a day per session that makes requests
all day (`usage_counter`, one item per 10 s), up to 2.9 MB per device (capacity, a heartbeat per 15 s) and up to
115 MB per device whose full VM start queue changes at every 15 s sample, about 0.06-0.1 MB per subscription for the
quota readings and from day 90 about 0.09 MB per subscription for the samples.
Since decision B (`20261214164822_narrow_archives`) receipts and nonces add nothing: their copy triggers are gone, and
`outbox_receipt_removed` and `request_nonce_removed` keep only the rows archived before (about 0.2 KB per signed
request until then, exported with the owner of its key; on production only those taken since
`20261215011719_empty_six_archives` emptied them at 03:40 UTC on 2026-12-15, #1256, section 8) until the classes
`receipt-archive` and `nonce-archive` remove them; the raw samples add only those no rollup took in, and the checkpoint archive only the chunks of the last
checkpoint of each session, of logs and uploads.
The repository names no
count of signed requests, sessions, devices or subscriptions: measure them (the signed requests of the last 600 s:
`SELECT count(*) FROM hub.request_nonce;`, the live replay window).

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

The classes of section 3 remove, with the owner's approval, rows of these keep tables that are no real data; they do
not change the hub's own growth.
Measure the real daily growth after a cleanup with the `growth` line of
`storage-cleanup --measure` and keep the threshold of `agent-hub-database-growth` (section 5) in step with it.

## 7. The data volume

- `AGENT_HUB_DATA_VOLUME_DIR=<a directory on the file system of the database>`: the job `storage.textfile` adds
  `agent_hub_data_volume_size_bytes`, `…_free_bytes` and `…_used_ratio` to `agent_hub.prom`.
  The hub runs beside
  PostgreSQL, not in it: mount any directory of the database's file system read-only into the hub's container (for
  example the parent of the data directory) and name that mount.
  Without the setting the three lines are left out.
- Alert `agent-hub-data-volume-warning` (warning, 10 min): above 80 % used.
  Look at `agent_hub_table_bytes`; the usual
  cause is `context_chunk` or, since E-66, its archive `context_chunk_removed`.
  The job `storage.context_retention`
  moves the checkpoints of tasks closed 30 days ago into their archives, as before; a move alone frees no disk.
  By hand, rows leave the archives only through an approved class of section 3, so a delete outside it is no answer to this alert.
  `context_chunk_removed` empties itself after 72 hours ([ADR-3022](../adr/3022-what-the-hub-stops-keeping.md)); when it still grows, look for the log line `storage.context_archive chunks= bytes=`.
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
- `hub.audit` and `hub.session_transition` are vacuumed after 10,000 inserted rows instead of a fifth of the table (migration `20261214231626_insert_vacuum_routing_tables`, ADR-111 addendum of 2026-12-14 on the visibility map), so the routing's index-only reads find their pages all-visible except a tail of about 10,000 rows.
  Whether the insert vacuum keeps up:
  `SELECT relname, n_ins_since_vacuum, last_autovacuum, relpages, relallvisible FROM pg_stat_all_tables JOIN pg_class ON pg_class.oid = relid WHERE relid IN ('hub.audit'::regclass, 'hub.session_transition'::regclass);`
- `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES` (32 MiB) bounds one checkpoint.
  A runner keeps the limit a refusal named for that
  session and does not send its larger checkpoints again (log line `upload_skipped`) until it restarts: after raising
  the limit at the hub, restart the runners, or those sessions' larger checkpoints stay local.

## 8. The drop of #1133 and production: no operator step

The owner decided that production never runs the full drop (R2, [ADR-111](../adr/111-bounded-hub-storage.md) addendum 2026-12-14).
Migration `20261214104832_drop_unneeded_archives` (#1133) is on develop and stays as merged: it drops six archives with all their rows wherever its text runs.
DEV and STG ran it.
`agent-hub migrate` of every commit that carries #1224 never runs it where `20261214151831_restore_archives` is loaded as well (`agent_hub.db.migrate.RECORDED_ONLY`): it stores the drop's row with its version, name and checksum in the same transaction as the other pending migrations and runs nothing of it, so the restore changes nothing on production.
The release therefore needs no step by hand, also as the automatic production release, which has no place for one between stopping the hub and `agent-hub migrate`.
A release from a commit with #1133 but without #1224 would still run the drop: release production only from a commit that carries #1224.

Do not insert the row by hand before the release: the previous release knows no file of this version, so its `agent-hub migrate` (and `--plan`) refuses the database (`failed checksum`) while the row exists, and compose starts its hub only after that migrate.
Then the way back of the automatic release (starting the previous release again) and every restart of the running hub, for example after a reboot, leave the hub down.
A red `agent-hub migrate` rolls back the row of the drop with everything else, so the previous release accepts the database again.

Production's release of 2026-12-15 took that path: the drop is recorded there without having run, the restore is applied, and the six archives kept every row.
There is no operator step.

**The rows go with migration `20261215011719_empty_six_archives`** (the owner's decision of 2026-12-15, verbatim: „löschen“; [ADR-111](../adr/111-bounded-hub-storage.md) addendum 2026-12-15).
In the one transaction of `agent-hub migrate`, while the hub is stopped, it empties each of the six archives that holds a row by `TRUNCATE` and leaves an empty one untouched.
For an archive with rows it disables exactly its trigger `<archive>_no_truncate`, truncates and enables that trigger always again.
Its last step fails if an append-only trigger (`<table>_no_change` or `<table>_no_truncate`) of any `*_removed` table of the schema, the two object archives included, is not enabled always at that point; its last step does not detect a missing trigger.
The `<archive>_no_truncate` trigger of an archive it empties (one of the six that holds rows) is enabled always by the migration itself, whatever its state before, so of the existing triggers only one it leaves untouched can fail the run: every `<table>_no_change`, and the `<table>_no_truncate` of an empty archive or of an object archive.
A missing `<archive>_no_truncate` of an archive with rows fails the run at its `DISABLE TRIGGER`, with nothing changed; every other missing trigger passes.
The table keeps its catalog (columns, identity, index, triggers, owner, grants); the files of the heap, the TOAST table and every index go back to the file system at the commit, without `VACUUM FULL`.
It locks only an archive with rows (ACCESS EXCLUSIVE) and reads one row of each archive to decide; it does not touch the copy triggers on the live tables, `context_object_removed`, `attachment_object_removed` or any other table.

- Production: `context_chunk_removed` 50 GB, `metric_sample_removed` 2.1 GB, `request_nonce_removed` 1.5 GB and `outbox_receipt_removed` 1.1 GB are emptied, about 54.7 GB of table data (measured 2026-12-15); `attachment_chunk_removed` and `metric_rollup_removed` are empty and stay untouched.
- DEV and STG: an archive that has collected rows since its restore is emptied as well; an empty one is not touched.
- A fresh database: nothing changes.
  A second run is `unchanged`; a failure later in the same run rolls it back.
- The rows come back only from a copy taken before, such as the restore point the release takes before a pending migration ([platform-release.md](platform-release.md) §0 step 3, ADR-618 §1).
  It is one physical copy of about the database's size, replaced by the next release with a pending migration.
  After a red health check, step 6 restores it; the rows are back, and the next attempt empties the archives again.
- A reader that holds a lock on an archive during the migration (for example a backup still running) makes `agent-hub migrate` end with `failed lock` after 60 s (`LOCK_TIMEOUT_MS`), with nothing changed.

Check before the release (read-only, with the new image): `agent-hub migrate --plan --list` lists `20261215011719` as pending; note `SELECT pg_size_pretty(pg_total_relation_size('hub.context_chunk_removed'));`, the same for the other five archives, and `SELECT pg_database_size(current_database());`.
Check that every `*_removed` table has its two append-only triggers, enabled always, since the migration's last step does not detect a missing one; the query shows `2` for each of the eight archives:

```sql
SELECT c.relname, count(t.oid) FILTER (WHERE t.tgenabled = 'A') AS enabled_always
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'hub'
LEFT JOIN pg_trigger t ON t.tgrelid = c.oid AND t.tgname IN (c.relname || '_no_change', c.relname || '_no_truncate')
WHERE c.relkind = 'r' AND c.relname LIKE '%\_removed' GROUP BY c.relname ORDER BY c.relname;
```

A table with less holds the release until its trigger is back and enabled always.
The restore point the release takes before the migration is a physical copy of the whole database on the backup volume, the archives included: before a release that empties them, the backup volume needs free space of at least `pg_database_size(current_database())` (`df -h` of the backup volume).

Check after the release: `agent-hub migrate --plan` shows nothing pending; each of the six archives holds no row right after it (then only what its copy trigger takes) and a few kB; `pg_database_size(current_database())` is about 54.7 GB smaller; `agent-hub audit verify` is green.
Production applied `20261215011719_empty_six_archives` at 03:40 UTC on 2026-12-15, without `20261214164822_narrow_archives`: the emptied archives refill with the full-copy triggers (before about 8.8 GB a day, measured 2026-12-12 to 2026-12-14; measured on production in the night of 2026-12-15, 20 minutes after the emptying: 54 MB in `context_chunk_removed`, about 3.9 GB a day at night).
The release that carries `20261214164822_narrow_archives` (its ID is older, so `agent-hub migrate --plan --list` lists it as pending and applies it late, ADR-504 section 3) narrows the copy triggers and deletes none of the rows taken since the emptying; then about 0.1 to 1.1 GB a day remain (estimate, [ADR-111](../adr/111-bounded-hub-storage.md) addendum B, **Expected**).
The measurement that replaces the estimate, read-only, a few days after that release: the JSON line `{"measure": "growth", ...}` of `agent-hub storage-cleanup --measure` (section 6; per archive and UTC day `[day, rows, bytes]`), and `SELECT pg_size_pretty(pg_total_relation_size('hub.context_chunk_removed'));` taken twice some hours apart.
`tests/platform/hub/storage/test_restored_archives.py` and `test_emptied_archives.py` run these paths.

## 9. The legacy read rows of the audit and the signed anchor

The owner decided on 2026-12-15 that the audit rows `read.device.pull`, `read.session.get_operation` and `read.session.get_subagent_result` from before the fixes #1128 and #1019 are removed ([ADR-063](../adr/063-audit-completeness-and-volume.md) §6, „Löschen mit neuem Ankerpunkt“).
The hub then sets a signed anchor from which `agent-hub audit verify` proves the chain without a gap again.
Before the anchor the chain is provable only up to the anchor.
Expected gain about 3 GB of `hub.audit`.
The rows are fixed by action and time in the code and in the database (`read.session.*` before 2026-12-14T07:04:42Z, `read.device.pull` before 2026-12-14T23:32:57Z, the releases that brought the fixes to `main`): the operator gives no date.
It runs once, on the production hub only, by hand, with a release that carries migration `20261215135608_audit_anchor`.
DEV and STG do not run it: there #1019 reached `develop` at 2026-12-12T14:31:47Z and #1128 at 2026-12-14T12:54:26Z, so the same times would also remove rows the fixed code wrote, which the owner's decision does not cover.
`agent-hub audit prune-reads --apply` refuses a hub whose public URL is not production's (`AGENT_HUB_PUBLIC_URL`, environment by ADR-758) with exit 2 and removes nothing; the dry run reads on every hub.

1. Before, read-only, in a container of its own as `audit verify` (runbook [hub-operation](hub-operation.md) §5):

   ```sh
   agent-hub audit verify                 # must be green: a chain that does not verify is refused by step 2
   agent-hub audit prune-reads            # the dry run: per action rows, first and last seq, bytes; the anchor (null)
   ```

   Note `SELECT pg_size_pretty(pg_total_relation_size('hub.audit'));` and `pg_database_size(current_database())`.
   The disk needs room for the write-ahead log of the removal (about the size of the removed rows) and, for step 4, for the copy of the kept rows of `hub.audit`.
2. The removal, as the owner, beside the running hub:

   ```sh
   AGENT_HUB_OWNER_DATABASE=… agent-hub audit prune-reads --apply      # one JSON line {"anchor": {...}, "created": true}
   ```

   One transaction: it reads and verifies the whole chain, removes the rows (batches of `--batch`, default 5000, through `hub.prune_audit_reads`) and writes the signed anchor; it runs about as long as `audit verify`.
   It locks only the removed rows, and the hub keeps appending meanwhile.
   The removal and the anchor commit together, so a single read of the hub sees the chain before or after them.
   `agent-hub audit verify` (and the restore check) reads the anchor and the whole chain in one snapshot (`REPEATABLE READ`, read only), so it too checks either the chain before the removal or the chain after it with its anchor, never a mix.
   The job `audit.verify` behind `GET /v1/orgs/{org}/audit/verify` takes no step while the removal runs (the removal holds the job's lock); in its next step a cursor that stood before the anchor starts again at it.
   A run that stops (killed, connection lost) changes nothing; run it again.
   Exit 1: the chain does not verify - nothing was removed; treat it as the incident of runbook [hub-operation](hub-operation.md) §5.
   A second run prints the existing anchor with `"created": false` and changes nothing.
3. Check: `agent-hub audit verify` exits 0 with `"proof":"from_anchor"` and the anchor, and says on stderr that the chain is proven without a gap from the anchor on and only up to the anchor before it.
   `agent-hub audit prune-reads` (dry run) shows 0 rows per action and the anchor.
   After the job's next pass `GET /v1/orgs/{org}/audit/verify` answers `"proof":"from_anchor"` with the anchor (`anchor`: its `seq`, hash, key, time and the removed rows) and `"broken_seq":null`.
   The web's "Verify chain" then shows the line "The chain is provable without a gap from the signed anchor at row <seq> (<time>) on; before it, only up to the anchor" (German „Die Kette ist ab dem signierten Ankerpunkt bei Eintrag <seq> (<Zeit>) lückenlos beweisbar; davor nur bis zum Ankerpunkt“).
   Its re-check line names the anchor instead of row 1: "Last full re-check up to row <n>, started <time>; since the anchor, re-checks start at its row <seq>", or without a complete re-check "No full re-check yet; re-checks start at the anchor's row <seq>".
   The re-check it names is the newest complete one the job stored, which may have started before the anchor; the first one that starts after the removal starts at the anchor.
   Keep the JSON line of the anchor with the release notes.
4. Giving the space back (section 4): `AGENT_HUB_OWNER_DATABASE=… agent-hub storage-reclaim --table audit`.
   `VACUUM FULL` of `hub.audit` holds its `ACCESS EXCLUSIVE` lock for the copy of the kept rows - about a minute per GB that remains (the audit was 9.3 GB on 2026-12-14) - and every request that writes an audit row waits: run it only in a maintenance window with the hub stopped.
   Without that window use `--table audit --plain`: the space is reused by new audit rows instead of given back.
   Then `pg_total_relation_size('hub.audit')` is about 3 GB smaller.

The export of every organization carries the anchor (`audit_anchor`), and the restore verifies the chain from it ([export-restore.md](export-restore.md)); an export taken before step 2 restores the chain without gaps as it was.
`tests/platform/hub/audit/test_anchor.py`, `test_anchor_verification.py` and `test_cli.py` run these paths.
