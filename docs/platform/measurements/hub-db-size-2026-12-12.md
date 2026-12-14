# Hub database size: what the 90 GB are (measurement and analysis, 2026-12-12 to 2026-12-14)

Task 01a2699c, pull request #1016.
The owner's order of 2026-12-12: the production hub database is 90 GB, which cannot be real data; find the bug, fix it, and make the database hold only real data.
This document is the report the task asked for: per table the bytes, what they are, the classification, the root cause with its evidence and the pull request that fixes it, then the cleanup, the owner's decisions, the figures still missing and the expected size.

Context: [ADR-111](../adr/111-bounded-hub-storage.md) (bounded hub storage, with its addenda), rules [E-46](../KONZEPT.md#e-46), [E-66](../KONZEPT.md#e-66) and [E-67](../KONZEPT.md#e-67), and the [runbook hub storage](../runbooks/hub-storage.md).
Code references are to `develop` at `bb80f379e` (2026-12-14) unless a commit is named.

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

| Day | Rows | Archived checkpoint bytes (estimate) |
|---|---|---|
| 2026-12-08 | 8,609 | 5.8 GB |
| 2026-12-09 | 7,490 | 7.9 GB |
| 2026-12-10 | 6,254 | 6.2 GB |
| 2026-12-11 | 8,316 | 13.1 GB |
| 2026-12-12 | 7,529 | 13.9 GB |

- 151 of 155 sampled commits name `pruned` 1: almost every commit moves the previous checkpoint of its task into the archive.
- Estimated archived checkpoint bytes from 2026-12-08 to 2026-12-14: about 53 GB in this workgroup alone.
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

- Bytes: 29 GB in the archive, 28 GB live; almost all of it is TOAST (2 MB and 6 MB heap).
- What the bytes are: sealed chunks of context checkpoints, workspace copies and logs (2 MiB per checkpoint chunk, 256 KiB per log chunk).
- Classification: archive mostly **bug** (copies superseded within the same session, owner decision a); live table mostly **file slack** plus old large checkpoints of closed tasks; workspace copies unbounded (#1046).

Root cause of the archive, with evidence:

1. The runner uploads the whole session archive (transcript plus what git does not hold) at every end of a turn and every 600 s while the session works.
   Evidence: `src/agent_runner/contexts/checkpoint.py:4-5` (a checkpoint is due when the guest reports `idle`, `suspended`, `stopped` or `failed`, and every `interval_s` while `working`), `src/agent_runner/contexts/env.py:49` and `src/agent_runner/config.py:264` (600 s), `src/agent_runner/contexts/store.py:128` (`mark_periodic`).
   Every upload is a full copy: each checkpoint is sealed under a key of its own and deltas were rejected ([ADR-111](../adr/111-bounded-hub-storage.md) section 1, "Incremental checkpoints").
2. The commit of a new checkpoint prunes the previous checkpoint of the task (`AGENT_HUB_CONTEXT_KEEP` 1).
   Evidence: `src/agent_hub/contexts/store.py:470` (`DELETE FROM hub.context_object ... OFFSET keep`).
3. Since migration `20261210092541_removed_archives` (commit `48d1f22e6`, 2026-12-10, rule E-66) the trigger `context_chunk_removed` copies every deleted chunk into the archive.
   Evidence: `src/agent_hub/db/migrations/20261210092541_removed_archives.sql:140-159`.
4. So every superseded checkpoint is kept for ever, although its transcript is a prefix of its successor's in the same session.
   Evidence from the production audit (`session.context_saved`, 2026-12-12): one session saved six copies of about 1.6 MB in 8 minutes for about 22 KB of new content.
   Rate: about 14 GB a day into the archive; 29 GB in the two days since the migration.
   The audit of the workgroup DFX alone confirms the order of magnitude (section 1.1): 6,000 to 8,600 commits a day, 151 of 155 sampled with `pruned` 1, and an estimated 5.8 to 13.9 GB archived a day.
   Consecutive checkpoints of a session are 0.01 to 2 % apart in size, and one session archived 421 MB in 5 hours for 10 to 80 KB of new content per commit.
   This conflicts with E-67 ("nichts doppelt").
5. **Checkpoint cadence: a double commit at the end of a turn.**
   Some sessions commit two checkpoints 15 to 64 s apart at each end of a turn (session `01a26b63`, section 1.1), two nearly identical full copies.
   The cause is not traced yet.
   Candidates: the end of the turn and a second report of the session's state (`idle` after `_missed_end`, or `mark_periodic` falling due right after it) each make a checkpoint due.
   The guard against an unchanged archive (`identical`, `checkpoint.py` step 3) compares the whole content, so a copy with a few changed bytes passes it.
   With decision a the second copy is no longer archived; a fix of the cadence (at most one checkpoint per session within a short time after the end of a turn) is a separate bug fix.

Root cause of the live table, with evidence:

- The rule of one checkpoint per task holds; the live table is not too many checkpoints.
- The file is the high-water mark of the churn before the faster vacuum (`0107_context_chunk_autovacuum`, ADR-111 addendum of 2026-12-08) and before the 32 MiB limit and the file-history change (E-67): 78 GB of file for 43 GB of live chunks on 2026-12-08.
  Hypothesis to confirm: most of the 28 GB is TOAST slack; the check is the file size against `sum(pg_column_size(ct))` of the live chunks (query 2 of the confirmation set on #1016).
- Old large checkpoints of closed tasks stay live for 30 days after the close (`AGENT_HUB_CONTEXT_CLOSED_DAYS`, ADR-111 section 1); they shrink as tasks take reduced checkpoints or reach the 30 days.
- Workspace copies are never pruned: `src/agent_hub/contexts/store.py:474-475` (`pruned = []` for `WORKSPACE`).
  Open pull request #1046 (another task, "The hub stores no workspace copies and no full logs") removes them at the source.

Fix pull requests:

- #1129 (branch `fix/hub-checkpoint-archive-no-superseded-chunks`): the archive keeps the row of a removed checkpoint but no longer copies the chunks of a checkpoint that a newer complete checkpoint of the same session supersedes; it waits for owner decision a.
- #1046 (another task): no workspace copies and no full logs in the hub.
- Already merged before this task: the file-history change, the 32 MiB object limit, the refusal before the first chunk and the faster vacuum (ADR-111 addenda of 2026-12-08), and #1042 and #1075 (no copies of code in a checkpoint).
- Live file slack: `agent-hub storage-reclaim --table context_chunk` in a maintenance window with the hub stopped (runbook section 4), owner decision j.

### 2.2 `hub.event` (20 GB): the signed event log (finding B)

- Bytes: 20 GB, of which 6.5 GB heap and about 13.5 GB TOAST and indexes; 5.77 M rows; 14 GB on 2026-12-08, so about 1.5 GB a day since.
- What the bytes are: the encrypted payload `ct` of every event, its canonical header and eleven indexes; the hub cannot read the payload, only the column `size` (`src/agent_hub/db/migrations/0001_hub.sql:282-311`).
- Classification: mostly **information** (conversation, tool calls, file changes, operations); the parts below are bugs, leftovers or owner decisions.

Parts:

1. **Browser pictures (bug, fixed).**
   A `browser.action` event carried the JPEG of the page after every action (ADR-085).
   Fixed at the source by #1041 (merged; the hub stores no browser pictures; #1018 is closed as superseded).
   The runbook records that `agent-hub storage-cleanup --phase browser` removed all 19,155 stored `browser.action` events (1.13 GB) from the production hub on 2026-12-12 ([runbook](../runbooks/hub-storage.md) section 3); the space returns to the disk only with a reclaim of `event`.
2. **Terminal recordings, if the E-46 cleanup never ran (leftover).**
   Rule E-46 orders that every stored `session.terminal` event goes, through one run of `agent-hub storage-cleanup --phase terminal` ([ADR-111](../adr/111-bounded-hub-storage.md) section 2).
   No run on production is recorded in the repository; on 2026-12-01 there were about 4.35 million such events, about 8 GB with their indexes.
   Whether any remain is the figure `SELECT count(*), sum(size) FROM hub.event WHERE kind = 'session.terminal'`; if they remain, the run is already ordered by E-46 and needs no new decision.
3. **`operation.result` without a cap (owner decision g).**
   The result of an operation is stored whole up to the event limit of 256 KiB (`src/agent_runner/operations/pipeline.py:91`, step "Result"), although the same text is in the session's transcript and its first 8192 characters again in `session.tool`.
   Its share is not measured yet; the duplicate answer of an operation reads it, so a cap must keep what a duplicate needs.
4. **Index candidates (owner decision i).**
   `event_received (received_at)` (`0001_hub.sql:311`): no query filters or sorts `hub.event` by `received_at` alone; drop it if `idx_scan` is 0.
   `event_kind_ref (kind, ref)` (`0001_hub.sql:310`): every query passes a non-empty `ref`, while most rows are session events with an empty `ref`; make it partial (`WHERE ref <> ''`).
   An index holds no data, so dropping or narrowing one deletes nothing under E-66.

Fix pull requests: #1041 (merged) for the pictures; the terminal run is an operator step of E-46; g and i wait for the owner and for the figures of `--measure`.

### 2.3 `hub.audit` (8.2 GB): the hash chain of the hub's actions (finding C)

- Bytes: 8.2 GB, of which 3.8 GB heap and 4.4 GB in thirteen indexes; 9.7 M rows; about 1.2 M rows (about 1 GB) a day on 2026-12-11 and 2026-12-12, against 0.5 M a day on 2026-12-04.
- What the bytes are: one row per action, at most 32 flat keys of detail (`src/agent_hub/audit/chain.py`); the volume is the row count, not large rows.
- Classification: **information** as a record, but three writers produce rows without information (below); the stored rows stay, because the table is an append-only hash chain (ADR-063, ADR-111 section 5).

Parts:

1. **Feed polls with a moving position (owner decision d, about 60 % of the rows).**
   The read key of the 300 s read window holds a fingerprint of the whole query (`src/agent_hub/http/readlog.py:111-113`: "pages, cursors and filters are different reads"; ADR-063 section 3).
   A feed polled with a moving position (`GET /v1/device/pull?cursor=`, `GET /v1/device/github-events?after=`, `GET /v1/scopes/{id}/events?after=`) never repeats a key, so every poll of every device is one row.
   Measured (section 1.1): `read.scope.events` and `audit.repeat` stay at about 43k rows a day in the workgroup DFX even on the quiet 2026-12-13, when all workgroups wrote only about 0.29 M rows.
   The fix needs an amendment of ADR-063 section 3: #1128 (branch `fix/hub-audit-feed-position-not-a-read-key`), a draft until the owner decides.
2. **`event.append` for every stored event, including a duplicate for `platform.read` (bug, fixed).**
   `src/agent_hub/events/store.py:471` writes one audit row per event unless its kind is summarised (`BATCHED_KINDS`, `src/agent_hub/audit/eventbatch.py:27`).
   A platform read of a session wrote the event `platform.read` and the read row `read.session.<tool>`: two rows for one read.
   Fixed by #1020 (merged): `platform.read` is summarised in `event.append_batch`.
   Measured (section 1.1): 157k `event.append` rows in the workgroup DFX on 2026-12-12, mostly for `workvm.run` events of about 550 B of ciphertext each.
   Summarising more bulk kinds (`workvm.run`, `workvm.state`, `operation.params`, `operation.result`) is owner decision e.
3. **Read polls from the runner outbox outside the read window (bug, fixed).**
   Repeated `read.session.get_operation` and `read.session.get_subagent_result` rows bypassed the 300 s window that every read over HTTP gets (about 0.33 GB).
   Fixed by #1019 (merged).
   Measured after #1019 and #1020 (section 1.1): `read.session.get_subagent_result` fell from 30k to 3.8k rows a day and `read.session.get_operation` from 17.7k to 5.2k in the workgroup DFX.
4. **`UNIQUE(hash)` (owner decision f).**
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
- `hub.request_nonce_removed` (0.7 GB in about two days; owner decision b).
  Every signed request inserts a nonce, which moves to the archive 600 s later (`src/agent_hub/http/nonces.py:26-41`; archive `20261210092541_removed_archives.sql:400`).
  A nonce is a random value whose only use is the replay check of the live table; the archive holds no information a person or the platform can use.
- `hub.outbox_receipt_removed` (0.45 GB in about two days; owner decision b).
  A receipt holds the hash of an item text the hub does not keep, plus its position, kind, status and time (`20261210092541_removed_archives.sql:234`); an accepted item is in its target table and a rejected one in the audit (`outbox.rejected`).
- `hub.metric_sample_removed` (0.8 GB in about two days; owner decision c).
  The raw 15-second samples leave the live table after 7 hours (`20261210092541_removed_archives.sql:266`); the 5-minute rollups keep average, maximum and newest value for 90 days, and device samples overlap with `device_load`.
- `hub.outbox_receipt` (0.9 GB) and `hub.metric_sample` (0.4 GB): **file slack**.
  The live tables hold one hour of receipts (about 4 MB) and seven hours of samples (about 70 MB); the files are the high-water mark of the former retention of 7 days and 48 hours ([ADR-111](../adr/111-bounded-hub-storage.md) section 3).
  `agent-hub storage-reclaim --table outbox_receipt --table metric_sample` gives the space back and deletes no data.
- `hub.metric_rollup` (0.36 GB): **information**, 90 days of rollups; nothing to fix.

## 3. The cleanup

The cleanup is `agent-hub storage-cleanup` of #1127 (branch `feat/hub-storage-cleanup-dry-run`).

- Every class of section 2 that is not information is a named class of the command, with its predicate and the reason why it is not information.
- By default the command is a dry run: it prints per class the rows and bytes it would remove and changes nothing.
- It removes only the classes the operator names with `--apply`, and only those the owner approved in this task with an explicit "ja" (E-66); each class removes in short batches and is idempotent, so a second run finds nothing.
- `agent-hub storage-cleanup --measure` prints the figures of section 5 read-only.
- Disk comes back only with `agent-hub storage-reclaim` afterwards ([runbook](../runbooks/hub-storage.md) section 4); the reclaim of `context_chunk` and `event` needs a maintenance window with the hub stopped.
- The runbook gets the steps of the command with its merge.

## 4. Owner decisions

Each with the recommendation first.

- **a. Superseded checkpoints.**
  Recommendation: yes.
  Stop archiving the chunks of a checkpoint that a newer complete checkpoint of the same session supersedes (#1129), and remove those already archived (about 27 GB).
- **b. Archives of nonces and receipts.**
  Recommendation: yes.
  Keep no archive of request nonces and outbox receipts, and remove the stored ones (about 1.15 GB, about 0.6 GB a day).
- **c. Archive of raw samples.**
  Recommendation: yes.
  The 5-minute rollup is the record; keep no archive of raw 15-second samples, and remove the stored ones (about 0.8 GB, about 0.4 GB a day).
- **d. Feed polls in the read audit.**
  Recommendation: yes.
  Amend ADR-063 section 3 so that the position of a feed poll opens no new read key (#1128); the stored rows stay.
- **e. More event kinds summarised in the audit.**
  Recommendation: yes.
  Summarise `workvm.run`, `workvm.state`, `operation.params` and `operation.result` in `event.append_batch` like the session's output; the events themselves stay.
- **f. `UNIQUE(hash)` of the audit.**
  Recommendation: yes, once `idx_scan` is 0.
  Drop the index (about 1 GB); the chain stays secured by `seq` and `prev_hash`.
- **g. Cap of `operation.result`.**
  Recommendation: yes, if `--measure` shows a material share.
  Cap the text of read-only operation results at 8192 characters like `session.tool`, keeping the fields a duplicate answer needs.
- **h. Measured memory in `device.capacity`.**
  Recommendation: yes.
  Leave `vm_memory_used_mib` out of the watched capacity, and remove the versions that differ only in it.
- **i. Indexes of `hub.event`.**
  Recommendation: yes, once `idx_scan` confirms it.
  Drop `event_received` and make `event_kind_ref` partial.
- **j. Reclaim.**
  Recommendation: yes.
  Run `storage-reclaim` for `outbox_receipt`, `metric_sample` and `row_history` at a quiet time, and for `context_chunk`, `event` and the archives after the approved cleanup in a maintenance window with the hub stopped.

## 5. Figures still missing

No session of the platform can read the production database; the figures below come from `agent-hub storage-cleanup --measure` (#1127) once it runs on the hub, or from the read-only queries posted on #1016.

- The live bytes of `context_chunk` against its file (the slack) and the bytes of workspace copies, logs and checkpoints of closed tasks.
- The bytes of the archive that a newer complete checkpoint of the same session supersedes (the 27 GB of decision a are an estimate from the audit).
- The stored `session.terminal` events, and the bytes per event kind and per day (the share of `operation.result` and what makes the growth of `event`).
- The audit rows per action of the rows without a workgroup (the 60 % of feed polls are inferred from the code and the visible 40 %).
- `idx_scan` of the indexes of `event` and `audit`, with the time of the last reset of the statistics.
- The versions of `row_history` per table, and those of `device.capacity` that differ only in the measured memory.

## 6. Expected size and growth

Every figure in this section is an estimate until `--measure` confirms it.

Size after the fixes, the approved cleanup and the reclaim, starting from 90 GB:

| Step | Less | Basis |
|---|---|---|
| superseded checkpoint archive (a) | about 27 GB | audit estimate, section 2.1 |
| TOAST slack of `context_chunk` after the reclaim (j) | about 20 to 25 GB | unmeasured; live chunks assumed at 3 to 8 GB |
| nonce, receipt and sample archives (b, c) | about 2 GB | 0.7 + 0.45 + 0.8 GB measured |
| slack of the live receipts and samples (j) | about 1.2 GB | 0.9 + 0.4 GB measured, less the live rows |
| browser pictures removed on 2026-12-12, after the reclaim of `event` | about 1.1 GB | runbook section 3 |
| result | about 34 to 39 GB | – |

What remains in that result: `event` about 19 GB, `audit` about 8 GB, live checkpoints about 3 to 8 GB, the rest of the archive about 2 GB, rollups and the other tables about 1 GB.

The figure of 10 to 15 GB the task aimed at is not reached by these classes alone.
It needs about 20 GB less in `event` and `audit`, whose rows are information and stay under E-66.
Two parts can bring `event` down further: terminal recordings that remain from before E-46 (up to about 8 GB with their indexes, only if the cleanup of E-46 never ran), and the dead space of `event` given back by its reclaim; `--measure` shows both.
Decisions f and i give back about 1 GB of indexes of `audit` and a few hundred MB of `event`.

Growth per day:

- Before the fixes: about 14 GB of checkpoint archive, about 1 GB of audit (0.9 to 1.36 M rows a day from 2026-12-08 to 2026-12-12, section 1.1), about 1.5 GB of events, about 1 GB of nonce, receipt and sample archives.
- After a, b and c: the archives grow by the checkpoints of tasks that end (one per session) and by nothing else of the above.
- After #1019, #1020 and d: the audit grows by about 0.4 GB a day or less (the 60 % of feed polls become one row per reader and feed in 300 s).
- `event` is the open part: its growth of about 1.5 GB a day from 2026-12-08 to 2026-12-12 is not explained by the browser pictures (1.13 GB in all), so its kinds per day decide; with e and g it is expected to fall, not measured yet.
- Expected in total: well under 1 GB a day if the growth of `event` falls below about 0.5 GB a day; otherwise the growth of `event` sets the figure.

The database growth alert of #1127 fires when the growth exceeds the expected rate.
