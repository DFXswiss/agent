# Hub database size: what the 90 GB are (measurement and analysis, 2026-12-12 to 2026-12-14)

Task 01a2699c, pull request #1016.
The owner's order of 2026-12-12: the production hub database is 90 GB, which cannot be real data; find the bug, fix it, and make the database hold only real data.
This document is the report the task asked for: per table the bytes, what they are, the classification, the root cause with its evidence and the pull request that fixes it, then the cleanup, the owner's decisions, the figures still missing and the expected size.

Context: [ADR-111](../adr/111-bounded-hub-storage.md) (bounded hub storage, with its addenda), rules [E-46](../KONZEPT.md#e-46), [E-66](../KONZEPT.md#e-66) and [E-67](../KONZEPT.md#e-67), and the [runbook hub storage](../runbooks/hub-storage.md).
**Status of 2026-12-14 (after the report).**
The owner decided on 2026-12-14: the six archives of rows nothing reads are dropped (decision k, an amendment of [E-66](../KONZEPT.md#e-66)), which overtook decisions a, b and c, and decision d was taken.
#1133 (`5f0a51b0a`) recorded the decision and added the migration `20261214104832_drop_unneeded_archives` ([ADR-111](../adr/111-bounded-hub-storage.md) addendum 2026-12-14).
The archives are dropped on develop since #1133 (merged 2026-12-14); in production from the release that carries it (the release pull request #1152, staging to main, was still a draft on 2026-12-14).
Merged since: #1128 (decision d), #1144 (follow-up of #1135), #1046 (no workspace or log objects at the hub) and #1133; #1129 (decision a) is closed as superseded.
**Superseded on 2026-12-14 (later the same day):** the owner chose decision B, a narrower cleanup instead of the full drop of #1133 („der hub speichert alles was der hub bekommt, nicht was local passiert“, „diese Dinge löschen“).
The drop is not retired: migration `20261214104832_drop_unneeded_archives` stays as merged and drops the archives wherever it runs, and `20261214151831_restore_archives` creates them again, empty, wherever they are missing ([ADR-111](../adr/111-bounded-hub-storage.md) addendum 2026-12-14).
The owner decided that production never runs the full drop: the release that carries #1133 to production must not run without the required operator step ([runbook hub storage](../runbooks/hub-storage.md) §8); without it the full drop would run and about 49 GB of archive rows would be lost.
The narrower cleanup follows in its own pull request.
Dates in the notes are those of a decision or a merge, not of the effect in production.
Sections 2.1, 2.4, 3, 4 and 6 carry notes "Update of 2026-12-14"; sections 1.1, 2.3, 4a and 5 were updated in place.
The drop deletes three classes beyond the reasons given for it: the chunks of every removed checkpoint, including the last checkpoint of a session, the archived `dfx_key_state` receipts and the raw samples that reach no rollup.
Whether these three classes go is open: the owner asked on 2026-12-14 to examine first why they are deleted and whether that is sensible („erst tiefer untersuchen, warum werden die gelöscht und ist das sinnvoll?“); until the owner decides, the migration does not go to production.

Code references with a line number are pinned to `develop` at `bb80f379e`, the code of the state the report describes, unless a commit is named.
For `readlog.py` and `contexts/store.py` the text also names the state at `3ce63af79`; every other line reference holds at `bb80f379e` only.

## 1. Measured

Read-only on the production database `agent_hub`, 2026-12-12 about 10:30 CET.
Total means the table with its TOAST table and its indexes.

| Table | Total | Heap | Rows |
|---|---|---|---|
| `hub.context_chunk_removed` | 29 GB | 2 MB | 16,679 |
| `hub.context_chunk` | 28 GB | 6 MB | 46,394 |
| `hub.event` | 20 GB | 6.5 GB | 5.77 M |
| `hub.audit` | 8.2 GB | 3.8 GB | 9.7 M |
| `hub.outbox_receipt` | 0.9 GB | – | – |
| `hub.metric_sample_removed` | 0.8 GB | – | – |
| `hub.request_nonce_removed` | 0.7 GB | – | – |
| `hub.outbox_receipt_removed` | 0.45 GB | – | – |
| `hub.metric_sample` | 0.4 GB | – | – |
| `hub.metric_rollup` | 0.36 GB | – | – |
| every other table | below 0.2 GB each | – | – |

Consequences on that day: a full backup was 89 GB and a dump before a release about 53 GB; a production release failed for lack of backup space.

### 1.1 Figures from the platform audit (read 2026-12-14)

Source: the platform's audit view of the production `hub.audit`, read on 2026-12-14.
It shows only the rows of the workgroup DFX, except the global row counts, which follow from the running row number `seq`.
Bytes are sampled from the `size` of a sample of `session.context_saved` rows and are uncertain by about ±50 %.

Checkpoint commits of the workgroup DFX (`session.context_saved`):

| Day | Rows | Superseded checkpoint bytes (estimate) | What happened to them |
|---|---|---|---|
| 2026-12-08 | 8,609 | 5.8 GB | deleted |
| 2026-12-09 | 7,490 | 7.9 GB | deleted |
| 2026-12-10 | 6,254 | 6.2 GB | archived from the deployment of the archive on |
| 2026-12-11 | 8,316 | 13.1 GB | archived |
| 2026-12-12 | 7,529 | 13.9 GB | archived |

- The archive existed only from migration `20261210092541_removed_archives` (2026-12-10) until migration `20261214104832_drop_unneeded_archives` (on develop since #1133, merged 2026-12-14; in production from the release that carries it); before the archive, and after that release, the commit deletes a superseded checkpoint.
- Archived in the workgroup DFX from 2026-12-10 to 2026-12-12: at most 6.2 + 13.1 + 13.9 = 33.2 GB (estimate, ±50 %); the bound is high because 2026-12-10 counts whole although the archive started during that day, and 2026-12-12 counts whole although the measurement of section 1 was taken at 10:30.
  The measured archive of all workgroups was 29 GB at that time, within that range.
- 151 of 155 sampled commits name `pruned` 1: almost every commit removes the previous checkpoint of its task.
- Consecutive checkpoints of one session differ by 0.01 to 2 % in size.
- Session `01a26adf`: 14 commits of about 30 MB in 5 hours, 421 MB archived, for 10 to 80 KB of new content each.
- Session `01a26b63`: the commits come in pairs 15 to 64 s apart at each end of a turn, two nearly identical copies of 5 MB.

Audit rows per day, all workgroups (from `seq`):

| Day | Rows |
|---|---|
| 2026-12-08 | about 1.36 M |
| 2026-12-09 | about 1.32 M |
| 2026-12-10 | about 0.90 M |
| 2026-12-11 | about 1.20 M |
| 2026-12-12 | about 1.33 M |
| 2026-12-13 (a quiet day) | about 0.29 M |

Audit rows of the workgroup DFX on 2026-12-12, by action:

| Action | Rows |
|---|---|
| `event.append` | 157k |
| `read.scope.events` | 64k |
| `audit.repeat` | 50k |
| `event.append_batch` | 38k |
| `operation.accepted`, `operation.executing`, `operation.succeeded` | about 25k each |

- The `event.append` rows are mostly `workvm.run` events of about 550 B of ciphertext each.
- After #1019 and #1020, `read.session.get_subagent_result` fell from 30k to 3.8k rows a day and `read.session.get_operation` from 17.7k to 5.2k.
- `read.scope.events` and `audit.repeat` stay at about 43k rows a day even on the quiet 2026-12-13: they come from polling, not from work.

The classes used below:

- **Information**: data a person or the platform can use; E-66 protects it and it stays.
- **Bug**: bytes that should never have been written, written twice or kept although they carry no information; E-66 protects what is informative or useful, not bytes produced by a bug.
- **Owner decision**: the classification is not clear-cut, or the fix changes a rule (E-66, E-67, ADR-063); the owner decides (section 4).
- **File slack**: space in the table's files that holds no live row; it is given back by `agent-hub storage-reclaim` (runbook section 4) and deletes no data.

## 2. Per table

### 2.1 `hub.context_chunk_removed` (29 GB) and `hub.context_chunk` (28 GB): checkpoints (finding A)

**Update of 2026-12-14.**
Migration `20261214104832_drop_unneeded_archives` drops the trigger, table and function of the archive `hub.context_chunk_removed` (lines 22-24), on the owner's decision of 2026-12-14, recorded by #1133 (ADR-111 addendum 2026-12-14).
It is on develop since #1133 (merged 2026-12-14); in production from the release that carries it.
The archive held 45 GB (27,488 rows) on 2026-12-14 at 10:05 UTC, measured read-only (same addendum).
From that release on the commit of a checkpoint deletes the superseded one again without a copy; `hub.context_object_removed` keeps the metadata of what existed.
So decision a is overtaken, #1129 is closed as superseded, and the root cause of the archive below describes the time from 2026-12-10 until that release.

- Bytes: 29 GB in the archive, 28 GB live; almost all of it is TOAST (2 MB and 6 MB heap).
- What the bytes are: sealed chunks of context checkpoints (with a workspace part until 2026-12-12), workspace copies and logs (2 MiB per checkpoint chunk, 256 KiB per log chunk).
- Classification: archive mostly **bug** (copies superseded within the same session; dropped by #1133); live table mostly **file slack** plus old large checkpoints of closed tasks; workspace copies stored until #1046 (merged 2026-12-14) is released.

Root cause of the archive, with evidence:

1. The runner uploads a whole checkpoint at every end of a turn and every 600 s while the session works.
   Evidence: `src/agent_runner/contexts/checkpoint.py:4-5` (a checkpoint is due when the guest reports `idle`, `suspended`, `stopped` or `failed`, and every `interval_s` while `working`), `src/agent_runner/contexts/env.py:49` and `src/agent_runner/config.py:264` (600 s), `src/agent_runner/contexts/store.py:128` (`mark_periodic`).
   Content: since 2026-12-12 a checkpoint holds no workspace, only `context.json`, the transcript and `git.json` v2 (repository, branch, the newest pushed commit and an unpushed commit after it; no file content) ([ADR-111](../adr/111-bounded-hub-storage.md) section 1, E-67 as sharpened on 2026-12-12).
   Until then it held the transcript plus what git did not hold; the bullet "Incremental checkpoints" of ADR-111 section 1 describes only those older checkpoints.
   Every upload is still a full copy of the transcript: each checkpoint is sealed under a key of its own, with no delta to the one before, so finding A stands for the checkpoints of today as well.
2. The commit of a new checkpoint prunes the previous checkpoint of the task (`AGENT_HUB_CONTEXT_KEEP` 1).
   Evidence: `src/agent_hub/contexts/store.py:470` at `bb80f379e` (`DELETE FROM hub.context_object ... OFFSET keep`); at `3ce63af79` the same delete is at lines 432-436.
3. From migration `20261210092541_removed_archives` (commit `48d1f22e6`, 2026-12-10, rule E-66) until its drop (merged with #1133 on 2026-12-14, in production with the release that carries it) the trigger `context_chunk_removed` copies every deleted chunk into the archive.
   Evidence: `src/agent_hub/db/migrations/20261210092541_removed_archives.sql:140-159`; dropped by `20261214104832_drop_unneeded_archives.sql:22-24`.
4. So in that time every superseded checkpoint was kept, although its transcript is a prefix of its successor's in the same session.
   Evidence from the production audit (`session.context_saved`, 2026-12-12): one session saved six copies of about 1.6 MB in 8 minutes for about 22 KB of new content.
   Rate: about 14 GB a day into the archive; 29 GB in the two days since the migration.
   The audit of the workgroup DFX alone confirms the order of magnitude (section 1.1): 6,000 to 8,600 commits a day, 151 of 155 sampled with `pruned` 1, and an estimated 6.2 to 13.9 GB a day of superseded checkpoints archived since 2026-12-10.
   Consecutive checkpoints of a session are 0.01 to 2 % apart in size, and one session archived 421 MB in 5 hours for 10 to 80 KB of new content per commit.
   This conflicts with E-67 ("nichts doppelt").
5. **Checkpoint cadence: a double commit at the end of a turn.**
   Some sessions commit two checkpoints 15 to 64 s apart at each end of a turn (session `01a26b63`, section 1.1), two nearly identical full copies.
   Example from the audit: session `01a265b0` saved 347,288 B at 10:28:14 and 349,727 B at 10:28:42.
   Cause: `mark_periodic` (`src/agent_runner/contexts/store.py:128`) counted the time a session was idle toward the 600 s timer.
   So the first export round after a pause took a periodic checkpoint seconds into the next turn, and the end of that turn took a second full copy.
   Fix: #1135 (merged 2026-12-14) starts the clock at the start of the turn (`store.working_since`); it is a bug fix and needs no owner decision.
   Its follow-up #1144 (merged as `3ce63af79`) keeps a prompt typed into an open turn from moving the clock.
   A further follow-up for a checkpoint request that arrives during an export is #1172 (open): each checkpoint request gets a number (`due_seq`), and a take or drop clears only the request it read.

Root cause of the live table, with evidence:

- The rule of one checkpoint per task holds; the live table is not too many checkpoints.
- The file is the high-water mark of the churn before the faster vacuum (`0107_context_chunk_autovacuum`, ADR-111 addendum of 2026-12-08) and before the 32 MiB limit and the file-history change (E-67): 78 GB of file for 43 GB of live chunks on 2026-12-08.
  Later that day an operator measured about 19.5 GB of live chunks (ADR-111 addendum "a refused checkpoint stores nothing").
  Hypothesis to confirm: a large part of the 28 GB is TOAST slack, about 8.5 GB if the live chunks are still the 19.5 GB of 2026-12-08.
  It is up to about 25 GB if they shrank to an assumed floor of 3 GB (no measurement or source; a figure chosen to bound the range).
  The check is the file size against `sum(pg_column_size(ct))` of the live chunks (query 2 of the confirmation set on #1016).
- Old large checkpoints of closed tasks stay live for 30 days after the close (`AGENT_HUB_CONTEXT_CLOSED_DAYS`, ADR-111 section 1); they shrink as tasks take reduced checkpoints or reach the 30 days.
- At `bb80f379e` workspace copies were never pruned: `src/agent_hub/contexts/store.py:474-475` (`pruned = []` for `WORKSPACE`).
  That branch no longer exists at `3ce63af79`: the commit prunes checkpoints only (lines 430-436).
  Since #1046 (another task, merged as `c3d31e64a`) the hub takes no object of kind `workspace` or `log` (`src/agent_hub/contexts/store.py:54-59`, ADR-111 addendum of 2026-12-12 "no logs and no workspace copies at the hub").
  The copies and logs stored before stay under E-66.

Fix pull requests:

- #1129 (branch `fix/hub-checkpoint-archive-no-superseded-chunks`): closed as superseded by #1133, which drops the archive (merged 2026-12-14).
- #1135 (merged 2026-12-14): the 600 s timer counts only working time, so a turn no longer produces two copies (item 5); #1144 (merged) is its follow-up.
- #1046 (another task, merged): no workspace copies and no logs at the hub.
- Already merged before this task: the file-history change, the 32 MiB object limit, the refusal before the first chunk and the faster vacuum (ADR-111 addenda of 2026-12-08), and #1042 and #1075 (no copies of code in a checkpoint).
- Live file slack: `agent-hub storage-reclaim --table context_chunk` in a maintenance window with the hub stopped (runbook section 4), owner decision i.

### 2.2 `hub.event` (20 GB): the signed event log (finding B)

- Bytes: 20 GB, of which 6.5 GB heap and about 13.5 GB TOAST and indexes; 5.77 M rows; 14 GB on 2026-12-08, so about 1.5 GB a day since.
- What the bytes are: the encrypted payload `ct` of every event, its canonical header and eleven indexes; the hub cannot read the payload, only the column `size` (`src/agent_hub/db/migrations/0001_hub.sql:282-311`).
- Classification: mostly **information** (conversation, tool calls, file changes, operations); the parts below are bugs, leftovers or owner decisions.

Parts:

1. **Browser pictures (bug, fixed at the source; owner decision f for the stored ones).**
   A `browser.action` event carried the JPEG of the page after every action (ADR-085).
   Fixed at the source by #1041 (merged; the hub stores no browser pictures; #1018 is closed as superseded by it).
   The runbook records that `agent-hub storage-cleanup --phase browser` removed 19,155 stored `browser.action` events (1.13 GB) from the production hub on 2026-12-12 ([runbook](../runbooks/hub-storage.md) section 3).
   Decision f covers whatever the dry run still finds; the space returns to the disk only with a reclaim of `event`, which decision i does not include, and is otherwise reused by new events.
2. **Terminal recordings, if the E-46 cleanup never ran (leftover; owner decision j).**
   Rule E-46 orders that every stored `session.terminal` event goes, through one run of `agent-hub storage-cleanup --phase terminal` ([ADR-111](../adr/111-bounded-hub-storage.md) section 2).
   No run on production is recorded in the repository; on 2026-12-01 there were about 4.35 million such events, about 8 GB with their indexes.
   Whether any remain is the figure `SELECT count(*), sum(size) FROM hub.event WHERE kind = 'session.terminal'`, part of `--measure`.
3. **Operation results and run outputs (decided and built for new events).**
   Until 2026-12-12 an `operation.result` event held the whole result, up to the event limit of 256 KiB, and `workvm.run` and `test.run` held the head and tail of the output.
   Since the owner's decision of 2026-12-12 ("agent hub soll keine code kopieren speichern, das macht git") stored operations carry no file contents ([ADR-111](../adr/111-bounded-hub-storage.md) addendum 2026-12-12).
   `operation.params` and `operation.result` hold a stored form with contents by size and SHA-256 (`src/agent_runner/operations/pipeline.py:91-93`), and `workvm.run` and `test.run` carry no output, only its size.
   Only the events stored before 2026-12-12 still hold such contents; they are sealed and kept under E-66, and their share is part of `--measure`.
4. **Index candidates (owner decision g).**
   `event_received (received_at)` (`0001_hub.sql:311`): no query filters or sorts `hub.event` by `received_at` alone; decision g drops it if `idx_scan` is 0.
   `event_kind_ref (kind, ref)` (`0001_hub.sql:310`): every query passes a non-empty `ref`, while most rows are session events with an empty `ref`; making it partial (`WHERE ref <> ''`) is a later proposal, not part of the decisions.
   An index holds no data, so dropping or narrowing one deletes nothing under E-66.

Fix pull requests: #1041 (merged) for the pictures; f, g and j wait for the owner and for the figures of `--measure`.

### 2.3 `hub.audit` (8.2 GB): the hash chain of the hub's actions (finding C)

- Bytes: 8.2 GB, of which 3.8 GB heap and 4.4 GB in thirteen indexes; 9.7 M rows; about 1.2 M rows (about 1 GB) a day on 2026-12-11 and 2026-12-12, against 0.5 M a day on 2026-12-04.
- What the bytes are: one row per action, at most 32 flat keys of detail (`src/agent_hub/audit/chain.py`); the volume is the row count, not large rows.
- Classification: **information** as a record, but three writers produce rows without information (below); the stored rows stay, because the table is an append-only hash chain (ADR-063, ADR-111 section 5).

Parts:

1. **Feed polls with a moving position (owner decision d, about 60 % of the rows).**
   The read key of the 300 s read window held a fingerprint of the whole query (`src/agent_hub/http/readlog.py:111-113` at `bb80f379e`: "pages, cursors and filters are different reads"; ADR-063 section 3).
   At `3ce63af79` `query_key` leaves a route's position parameters (`read_cursor`) out of the fingerprint (`readlog.py:113-116`, ADR-063 section 3 addendum of 2026-12-14).
   A feed polled with a moving position (`GET /v1/device/pull?cursor=`, `GET /v1/device/github-events?after=`, `GET /v1/scopes/{id}/events?after=`) never repeats a key, so every poll of every device is one row.
   Measured (section 1.1): `read.scope.events` and `audit.repeat` stay at about 43k rows a day in the workgroup DFX even on the quiet 2026-12-13, when all workgroups wrote only about 0.29 M rows.
   The fix amends ADR-063 section 3: #1128 (branch `fix/hub-audit-feed-position-not-a-read-key`), merged as `835d2cd31` after the owner decided d.
2. **`event.append` for every stored event, including a duplicate for `platform.read` (bug, fixed).**
   `src/agent_hub/events/store.py:471` writes one audit row per event unless its kind is summarised (`BATCHED_KINDS`, `src/agent_hub/audit/eventbatch.py:27`).
   A platform read of a session wrote the event `platform.read` and the read row `read.session.<tool>`: two rows for one read.
   Fixed by #1020 (merged): `platform.read` is summarised in `event.append_batch`.
   Measured (section 1.1): 157k `event.append` rows in the workgroup DFX on 2026-12-12, mostly for `workvm.run` events of about 550 B of ciphertext each.
   Auditing `workvm.run`, `workvm.state`, `operation.params` and `operation.result` only in the per-minute summary is owner decision e.
3. **Read polls from the runner outbox outside the read window (bug, fixed).**
   Repeated `read.session.get_operation` and `read.session.get_subagent_result` rows bypassed the 300 s window that every read over HTTP gets (about 0.33 GB).
   Fixed by #1019 (merged).
   Measured after #1019 and #1020 (section 1.1): `read.session.get_subagent_result` fell from 30k to 3.8k rows a day and `read.session.get_operation` from 17.7k to 5.2k in the workgroup DFX.
4. **`UNIQUE(hash)` (owner decision g).**
   The index of `hash text NOT NULL UNIQUE` (`0001_hub.sql:647`) is estimated at about 1 GB; no code looks a row up by its hash, and the chain is secured by `seq` and `prev_hash`.
   It is an integrity constraint, so dropping it is the owner's decision, after `idx_scan` confirms it is unused.

### 2.4 `hub.row_history` and the smaller tables (finding D)

- `hub.row_history`: the copies of rows that the hub overwrote or deleted (trigger `hub.keep_row()`, migration `20261210092540_row_history`, rule E-66).
  1. **VM start queue (bug, fixed).**
     The runner derived each entry's `since` from two clocks on every sample, so `entries` differed by milliseconds every 15 s and every sample wrote a version of up to about 20 KB per device with a waiting queue.
     Fixed by #1021 (merged): the ticket stores its wall time once (`src/agent_runner/admission.py:218-220`, `since_wall`), and the hub keeps the stored queue when only the jitter changed.
  2. **Versions that change only a timestamp (bug, fixed).**
     Fixed by #1022 (merged; migration `20261212095639_row_history_bumps`).
  3. **`device.capacity` with the measured memory (owner decision h).**
     The trigger watches `capacity` as a whole (`20261210092540_row_history.sql:201,204`), and `capacity` holds `vm_memory_used_mib`, the measured use (`src/agent_runner/vm/capacity.py:143`), so nearly every heartbeat writes a version, although the same measurement is in `device_load` and `metric_sample`.
- **Update of 2026-12-14:** migration `20261214104832_drop_unneeded_archives` (lines 30-44) drops all of `hub.outbox_receipt_removed`, `hub.metric_sample_removed`, `hub.metric_rollup_removed` and `hub.request_nonce_removed`, each with its trigger and function, on the owner's decision of 2026-12-14.
  It keeps no receipts of `item_kind` `dfx_key_state` and no samples without a rollup; those qualifiers of decisions b and c below were the proposal that this decision overtook.
  On 2026-12-14 at 10:05 UTC the dropped archives held 781 MB, 1758 MB and 1188 MB (receipts, samples, nonces; the rollup archive was below 403 MB) (ADR-111 addendum 2026-12-14).
  The migration is on develop since #1133 (merged 2026-12-14); in production from the release that carries it, from which on the retention jobs of the live tables delete again without a copy.
- `hub.request_nonce_removed` (0.7 GB in about two days; owner decision b, overtaken).
  Every signed request inserted a nonce, which moved to the archive 600 s later (`src/agent_hub/http/nonces.py:26-41`; archive `20261210092541_removed_archives.sql:400`).
  A nonce is a random value whose only use is the replay check of the live table; the archive held no information a person or the platform can use.
- `hub.outbox_receipt_removed` (0.45 GB in about two days; owner decision b, overtaken).
  A receipt holds the hash of an item text the hub does not keep, plus its position, kind, status and time (`20261210092541_removed_archives.sql:234`); an accepted item is in its target table and a rejected one in the audit (`outbox.rejected`).
  The proposal kept the archived receipts of `item_kind` `dfx_key_state`; the decision of 2026-12-14 drops them all (#1133).
- `hub.metric_sample_removed` (0.8 GB in about two days; owner decision c, overtaken).
  The raw 15-second samples leave the live table after 7 hours (`20261210092541_removed_archives.sql:266`); the 5-minute rollups keep average, maximum and newest value for 90 days, and device samples overlap with `device_load`.
  The proposal deleted only archived raw samples that have a rollup; the decision of 2026-12-14 drops the whole archive (#1133).
- `hub.outbox_receipt` (0.9 GB) and `hub.metric_sample` (0.4 GB): **file slack**.
  The live tables hold one hour of receipts (about 4 MB) and seven hours of samples (about 70 MB); the files are the high-water mark of the former retention of 7 days and 48 hours ([ADR-111](../adr/111-bounded-hub-storage.md) section 3).
  `agent-hub storage-reclaim --table outbox_receipt --table metric_sample` gives the space back and deletes no data (owner decision i).
- `hub.metric_rollup` (0.36 GB): **information**, 90 days of rollups; nothing to fix.

## 3. The cleanup

The cleanup is `agent-hub storage-cleanup` of #1127 (branch `feat/hub-storage-cleanup-dry-run`).

- Every class of section 2 that is not information is a named class of the command, with its predicate and the reason why it is not information.
- By default the command is a dry run: it prints per class the rows and bytes it would remove and changes nothing.
- It removes only the classes the operator names with `--apply`, and only those the owner approved in this task with an explicit "ja" (E-66); each class removes in short batches and is idempotent, so a second run finds nothing.
- `agent-hub storage-cleanup --measure` prints the figures of section 5 read-only.
- Disk comes back only with `agent-hub storage-reclaim` afterwards ([runbook](../runbooks/hub-storage.md) section 4); the reclaim of `context_chunk` and `event` needs a maintenance window with the hub stopped.
- The runbook gets the steps of the command with its merge.

**The conflict with E-67.**
[E-67](../KONZEPT.md#e-67) says: „Code, der Daten löscht, wird nicht gebaut; Müll räumt der Betrieb von Hand auf.“
The owner's task order of 2026-12-12 asks for "a reviewed, idempotent migration or operator command with a dry run" and for the owner's approval of the dry-run figures before any run on production.
The two are reconciled as follows:

- The command of #1127 is no job of the hub: it runs only by hand, by the operator, per named class, after the owner's "ja"; this is the manual cleanup E-67 allows, made reviewable and repeatable.
- #1129 and decisions b and c are different: they make the hub's code stop archiving rows that leave a live table, a change of what E-66 and E-67 keep.
  They need the owner's explicit exception to E-66 and E-67, which is decision k.
- Update of 2026-12-14: the owner decided k on 2026-12-14 as an amendment of [E-66](../KONZEPT.md#e-66) ("Ergänzt am 2026-12-14"), not of E-67; #1133 (`5f0a51b0a`) recorded it with the migration `20261214104832_drop_unneeded_archives`.

## 4. Owner decisions

Decisions a to j as they were put to the owner on 2026-12-14, and decision k; the recommendation for each was yes.
Update of 2026-12-14: a, b and c were overtaken by the decision of k, which dropped the archives whole; d is decided and merged (#1128).
The drop goes further than the exceptions of a, b and c: it deletes the chunks of every removed checkpoint, including the last checkpoint of a session, the archived `dfx_key_state` receipts and the raw samples that reach no rollup.
Whether these three classes go is open: the owner asked on 2026-12-14 to examine first why they are deleted and whether that is sensible („erst tiefer untersuchen, warum werden die gelöscht und ist das sinnvoll?“); until the owner decides, the migration does not go to production.

- **a. Superseded checkpoints (overtaken).**
  Proposed: stop archiving the chunks of checkpoints that a newer complete checkpoint of the same session supersedes, keeping their metadata (#1129), and delete the existing ones after the dry run.
  Overtaken by the decision of 2026-12-14: #1133 drops the whole archive `hub.context_chunk_removed` (in production with the release that carries it), and #1129 is closed as superseded.
- **b. Archives of nonces and receipts (overtaken).**
  Proposed: drop the archives of request nonces and outbox receipts, except the receipts of `item_kind` `dfx_key_state`.
  Overtaken by the decision of 2026-12-14: #1133 drops both archives whole, with no exception.
- **c. Archive of raw samples (overtaken).**
  Proposed: the 5-minute rollup is the record; stop archiving raw 15-second samples, and delete the archived raw samples that have a rollup.
  Overtaken by the decision of 2026-12-14: #1133 drops the archives of raw samples and of rollups whole, with no rollup condition.
- **d. Feed polls in the read audit (decided, merged).**
  Amend ADR-063 section 3: the positions of feed polls are not new read keys (#1128, merged as `835d2cd31`).
- **e. Bulk events in the audit.**
  Audit `workvm.run`, `workvm.state`, `operation.params` and `operation.result` only in the per-minute summary.
- **f. Stored browser pictures.**
  Delete the stored `browser.action` pictures after the dry run; no new ones arrive since #1041.
- **g. Unused indexes.**
  Drop `UNIQUE(hash)` of the audit and `event_received` if `idx_scan` is 0.
- **h. Measured memory in `device.capacity`.**
  Stop versioning the measured memory of `device.capacity`.
- **i. Reclaim.**
  Run `storage-reclaim` (`VACUUM FULL`) of `context_chunk`, `outbox_receipt` and `metric_sample` in a maintenance window.
- **j. Terminal recordings.**
  Run `storage-cleanup --phase terminal` if terminal events remain.
- **k. Exception to E-66 for the archives (decided 2026-12-14).**
  Proposed: an exception to E-66 and E-67 so that the hub's code stops archiving the rows of a, b and c, recorded in KONZEPT as an addendum.
  Decided on 2026-12-14, wider than proposed, as an amendment of [E-66](../KONZEPT.md#e-66) ("Ergänzt am 2026-12-14 – was nichts liest und nichts braucht, wird gelöscht"; ADR-111 addendum 2026-12-14).
  The owner's words: „es zu wenig Speicherplatz auf der Festplatte hat, dann ist das nur der Fall, weil Dinge gespeichert wurden, die nicht gespeichert gehören. diese Dinge löschen.“
  #1133 (`5f0a51b0a`) recorded the decision; its migration `20261214104832_drop_unneeded_archives` drops the six archives of chunks of checkpoints, logs and attachments, receipts, raw samples, rollups and nonces; the audit, the platform log, the events, `hub.row_history` and the metadata of removed objects stay under E-66.

## 4a. Fix pull requests at a glance

- Merged:
  - #1019 (outbox read polls in the read window)
  - #1020 (`platform.read` audited once)
  - #1021 (VM start queue jitter)
  - #1022 (no timestamp-only versions)
  - #1041 (no browser pictures; it supersedes #1018)
  - #1128 (feed poll positions are no read keys, decision d; `835d2cd31`)
  - #1135 (the 600 s checkpoint timer counts only working time; merged 2026-12-14)
  - #1144 (its follow-up: a prompt typed into an open turn no longer moves the clock; `3ce63af79`)
  - #1133 (the decision of 2026-12-14 and the migration that drops the six archives; `5f0a51b0a`)
- #1172 (open): a follow-up for a checkpoint request that arrives during an export.
- Closed as superseded: #1129 (decision a), by #1133, which drops the archive (merged 2026-12-14).
- The cleanup tool: #1127 (branch `feat/hub-storage-cleanup-dry-run`).
- Another task, merged: #1046 (no workspace copies and no logs at the hub; `c3d31e64a`).

## 5. Figures still missing

No session of the platform can read the production database; the figures below come from `agent-hub storage-cleanup --measure` (#1127) once it runs on the hub, or from the read-only queries posted on #1016.

- The live bytes of `context_chunk` against its file (the slack) and the bytes of workspace copies, logs and checkpoints of closed tasks.
- No longer needed since the decision of 2026-12-14: the bytes of the archive that a newer complete checkpoint of the same session supersedes; the archive is dropped whole.
- The stored `session.terminal` events, and the bytes per event kind and per day (the share of the operation results and run outputs stored before 2026-12-12, and what makes the growth of `event`).
- The audit rows per action of the rows without a workgroup (the 60 % of feed polls are inferred from the code and the visible 40 %).
- `idx_scan` of the indexes of `event` and `audit`, with the time of the last reset of the statistics.
- The versions of `row_history` per table, and those of `device.capacity` that differ only in the measured memory.

## 6. Expected size and growth

Every expected size, share, slack and rate in this section is an estimate until `--measure` confirms it; the table sizes of 2026-12-14 in the update below are measured.

**Update of 2026-12-14: the expected size without the archives.**
Measured on 2026-12-14 at 10:05 UTC, read-only (ADR-111 addendum 2026-12-14): database 110 GB, of which `hub.context_chunk_removed` 45 GB, `hub.context_chunk` 28 GB, `hub.event` 21 GB, `hub.audit` 9277 MB, `hub.metric_sample_removed` 1758 MB, `hub.request_nonce_removed` 1188 MB, `hub.outbox_receipt` 883 MB, `hub.outbox_receipt_removed` 781 MB and `hub.metric_sample` 403 MB.
The migration `20261214104832_drop_unneeded_archives` drops about 49 GB of archives (45 + 1.76 + 1.19 + 0.78 GB and two smaller ones), so the addendum expects about 61 GB right after the release (110 − 49); this is the new starting point once the release that carries #1133 runs, and no archive of chunks, receipts, samples, rollups or nonces remains.
From there, still open and estimated:

| Part | Less | Condition |
|---|---|---|
| slack of the live receipts and samples (i) | about 1.2 GB | 0.88 + 0.40 GB measured on 2026-12-14, less about 0.08 GB of live rows |
| unused indexes (g) | about 1.1 to 1.3 GB | estimate below, only if `idx_scan` is 0 |
| TOAST slack of `context_chunk` (i) | about 8.5 to 25 GB | 28 GB file less live chunks of 19.5 GB (measured 2026-12-08) down to an assumed 3 GB |
| browser pictures (f) and terminal leftovers (j) | about 1.1 to 9.1 GB | only with a reclaim of `event` |

- After the release: about 61 GB.
- With the slack of the receipts and samples reclaimed and the indexes of g dropped: about 58.5 GB (61 − 1.2 − 1.1 to 1.3).
- With in addition the slack of `context_chunk` reclaimed: about 33.5 to 50 GB (58.5 − 25 to 58.5 − 8.5).
- With in addition the pictures and terminal leftovers removed and `event` reclaimed: about 24.5 to 49 GB (33.5 − 9.1 to 50 − 1.1).
- What stays is information under E-66: `event` about 12 to 20 GB (21 − 1.1 − 0 to 8), `audit` about 8 GB (9.3 − about 1.1 of index), the live checkpoints from an assumed 3 GB to 19.5 GB, the metadata of removed objects (small) and about 1.5 GB of other tables.

The source of these figures is the ADR-111 addendum 2026-12-14 ("Measured" and "Expected"); the database figure after the release is that addendum's expectation, to be confirmed by the measurement after the release.
After that release no archive of chunks, receipts, samples, rollups or nonces remains; only `context_object_removed` and `attachment_object_removed` (metadata, small) stay and grow.
The drop deletes three classes beyond the reasons given for it: the chunks of every removed checkpoint, including the last checkpoint of a session, the archived `dfx_key_state` receipts and the raw samples that reach no rollup.
Whether these three classes go is open: the owner asked on 2026-12-14 to examine first why they are deleted and whether that is sensible („erst tiefer untersuchen, warum werden die gelöscht und ist das sinnvoll?“); until the owner decides, the migration does not go to production.

The steps below are the state before the decision, the computation of 2026-12-12; decisions a, b and c in them are overtaken, and from the release that carries #1133 the archive bytes their rows count no longer exist.

Measured are only the table sizes of section 1 and the audit counts of section 1.1 (and those of 2026-12-14 in the update above); every share, slack and rate below is an estimate.

**Step 1 (as of 2026-12-12): the classes whose size is bounded by a measured table.**
Starting from 90 GB:

| Class | Less | Basis |
|---|---|---|
| superseded checkpoint archive (a) | up to about 28 GB | 151/155 × 29 GB measured = 28.3 GB; same-session share unknown |
| nonce and receipt archives (b) | about 1.15 GB | 0.7 + 0.45 GB measured, less the unmeasured `dfx_key_state` receipts |
| archived raw samples with a rollup (c) | up to 0.8 GB | 0.8 GB measured, less the unmeasured samples without a rollup |
| slack of the live receipts and samples (i) | about 1.2 GB | 0.9 + 0.4 GB measured, less about 0.08 GB of live rows |
| unused indexes (g) | about 1.1 to 1.3 GB | estimate below, only if `idx_scan` is 0 |
| result | about 57 GB or more | 90 − 28.3 − 1.15 − 0.8 − 1.2 − 1.2 |

How the estimates of step 1 are made:

- Decision a: 151 of 155 sampled commits removed a checkpoint, so up to 151/155 × 29 GB = 28.3 GB of the archive are superseded checkpoints.
  Decision a takes only those whose successor is a checkpoint of the same session; the share whose successor is the first checkpoint of a later session of the task is not measured (query 4 on #1016, part of `--measure`), so 28.3 GB is an upper bound and the result a lower bound.
- Decision g: an entry of `UNIQUE(hash)` holds a 64-character text (65 B, aligned to 72 B), an index tuple header of 8 B and a line pointer of 4 B, about 84 B; at a fill of 70 to 90 % of the pages that is about 95 to 120 B a row, × 9.7 M rows = about 0.9 to 1.2 GB.
  An entry of `event_received` holds a `timestamptz` (8 B), 8 B of header and 4 B of line pointer, about 20 B; at about 90 % fill (rows arrive in time order) about 22 B a row, × 5.77 M rows = about 0.13 GB.
  Together about 1.1 to 1.3 GB; the real sizes are in `pg_relation_size` of the indexes, part of `--measure`.

Condition, as of 2026-12-12: a and c deleted rows of an archive, which would have freed the disk only with a reclaim of that archive; a dropped archive (b) and a dropped index (g) free their files at once.
No longer true from the release that carries #1133: the archives of a, b and c are dropped whole (`DROP TABLE`), which gives their files back at the commit, without a reclaim (ADR-111 addendum 2026-12-14, "Locks and disk").

**Step 2: what depends on `--measure`.**

| Part | Less | Condition |
|---|---|---|
| TOAST slack of `context_chunk` (i) | about 8.5 to 25 GB | 28 GB file less live chunks of 19.5 GB (measured 2026-12-08) down to an assumed 3 GB |
| terminal recordings left from before E-46 (j) | 0 to about 8 GB | only if they remain, and only with a reclaim of `event` |
| browser pictures removed on 2026-12-12 (f) | about 1.1 GB | only with a reclaim of `event` |
| dead space of `event` | unknown | only with a reclaim of `event` |

A reclaim of `event` is not part of decision i; it needs a maintenance window of its own (about a minute per GB that remains, runbook section 4).

**Expected size, with its conditions:**

- With only the classes of step 1: about 57 GB or more.
- With the slack of `context_chunk` confirmed and reclaimed (i): about 32 to 49 GB or more (57 − 25 to 57 − 8.5).
- With in addition the pictures (1.1 GB) and the terminal leftovers (0 to 8 GB) removed and `event` reclaimed: about 23 to 48 GB or more (32 − 9.1 to 49 − 1.1).
- Both ranges assume that decision a removes its full upper bound of 28.3 GB; each GB of the archive whose successor is another session stays and raises both ranges by that GB, so they are lower bounds.
- What stayed in that computation was information under E-66: `event` about 11 to 19 GB (20 − 1.1 − 0 to 8), `audit` about 7 GB, the live checkpoints from an assumed 3 GB to 19.5 GB, 0.7 GB or more of the checkpoint archive (29 − 28.3) and about 1.5 GB of other tables.
  From the release that carries #1133 no checkpoint chunk archive remains (see the update above).
  A size of 15 GB or less is not reachable while `event` and `audit` keep their rows.

**Expected growth after the fixes:**

- Checkpoint archive: from 2026-12-10 an estimated 6.2 to 13.9 GB a day archived in the workgroup DFX alone (section 1.1, ±50 %).
  From the release that carries #1133 none: the archive is dropped, and the live table keeps one checkpoint per task (closed tasks for 30 days), with #1135 and #1144 cutting the duplicate copies of a turn.
- Nonce, receipt, sample and rollup archives: before about 1 GB a day (0.7 + 0.45 + 0.8 GB in about two days, measured); from the release that carries #1133 none, because the archives are dropped and the retention jobs delete again.
- Audit: measured 0.9 to 1.36 M rows a day (about 1 GB at about 850 B a row) from 2026-12-08 to 2026-12-12.
  After d (merged; feed polls, about 60 % of the rows, inferred) and e (157k `event.append` rows a day in the workgroup DFX alone) an estimated 0.35 to 0.45 M rows, about 0.3 to 0.4 GB a day.
- `row_history`: small after #1021, #1022 and h; not measured.
- `event`: 14 GB on 2026-12-08 and 20 GB on 2026-12-12 (measured), about 1.5 GB a day, of unmeasured composition; the browser pictures (1.13 GB in all) explain little of it.
  Since 2026-12-12 operation results and run outputs carry no contents and `session.file` no patch (ADR-111 addendum 2026-12-12 and section 3), so the growth is expected to fall; how far is not measured.
  `--measure` gives its bytes per kind and day.
- In total: about 0.3 to 0.5 GB a day plus the growth of `event`; the live tables of checkpoints, receipts, samples and nonces are bounded by their retention.
  Under 1 GB a day holds if `event` grows by less than about 0.5 GB a day, a sufficient condition; the real bound is 0.5 to 0.7 GB a day (1 GB less the 0.3 to 0.5 GB of the rest); until `--measure` shows its kinds, `event` is the open part of the growth.

The database growth alert of #1127 fires when the growth exceeds the expected rate.
