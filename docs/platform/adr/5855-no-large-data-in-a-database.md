# ADR-5855: No large data in a database

Status: Accepted (2027-01-02), on the owner's decisions of that day (rule [E-111](../KONZEPT.md#e-111)).
This record states the rule, its measure and its two conditions, lists what breaks it today with measured sizes, and brings a static guard; it moves no data and changes no schema.
The thresholds of section 2 are a proposal that the guard applies until the owner sets others.
Every move is a later pull request, and section 9 names the existing rules that must be decided or amended before some of them.
It amends [ADR-111](111-bounded-hub-storage.md) (section 4, its bounds per table, in the part section 9 names) and points [ADR-072](072-session-context-resume.md) (section 5) to pull request #5846.

- [KONZEPT](../KONZEPT.md): [E-111](../KONZEPT.md#e-111), [E-66](../KONZEPT.md#e-66), [E-67](../KONZEPT.md#e-67), [E-87](../KONZEPT.md#e-87), [E-101](../KONZEPT.md#e-101), [E-105](../KONZEPT.md#e-105)
- Deviates from DESIGN.md: no
- Summary: a database holds only small live state; content, history and series live in a store outside it, the hub database stays within 2 GB, and every endpoint keeps its maximum.

## Context

The hub database measured 141 GB on 2027-01-02, in 556 tables.
Its ten largest tables hold 131.5 GB, and 52.8 GB of the whole are indexes.
Most of it is not state the hub needs to answer or decide: it is sealed content (event bodies, pieces of checkpoints, whole webhook bodies), history that is never read in bulk (audit rows, kept old rows, archives of removed rows) and time series (metric samples).
[ADR-111](111-bounded-hub-storage.md) bounded each table by a kind and removed copies, but it left content in columns and let records grow by decision.
A database of this size costs what the response-time rule cannot afford: large indexes, long vacuums, long backups and restores, and statements whose time depends on history.

## Decision

### 1. The rule

1. **Only what belongs in a database is in one.**
   That is small structured state: references, hashes, counters, timestamps, states and short texts.
2. **Content lives outside.**
   Large or unbounded content belongs in a store outside the database: binary pieces, archives, logs, transcripts, outputs, files, pictures and whole bodies.
   The row keeps only the reference, the hash, the size and the state of the object.
3. **History and series live outside.**
   The database holds the live state the hub needs to answer and to decide.
   What only records the past is appended to the store and read from there: events and records of closed tasks, audit rows, deliveries, kept old rows, transitions, archives of removed rows and metric samples.
4. **Every database of the platform.**
   The rule holds for the hub's PostgreSQL, the runner's device store, the guest journal, the record store and every other database the platform creates.
5. **The hub database stays within 2 GB.**
   The bound counts everything the database occupies: tables, their indexes and their out-of-line data.
6. **The response-time rule stays as it is, with the same rank as the bound.**
   Every endpoint of the Agent API keeps its maximum, 500 ms unless its row says otherwise, and so does every database statement ([E-87](../KONZEPT.md#e-87), [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)).
   The endpoints run on the small database; no move buys space with a slower call.

### 2. The measure

The measure is the number of bytes a column holds in total, not the size of one value.
The total is the largest value, times the rows that arise, times how long they stay.
A column of small values whose rows never go breaks the rule as much as a column of few large values.
One large value in a table with a handful of rows does not.

The rule is judged by measured bytes per column.
Today the hub measures bytes per table only: `agent_hub_table_bytes` and `agent_hub_database_bytes` in its textfile (`agent_hub.storage.textfile`, `agent_hub.storage.sizes`), and the operator's read-only figures of `agent_hub.storage.measure`.
Nothing measures a column, and nothing of it is served by the Agent API; section 10 proposes that measurement as its own pull request.

Until it exists, the guard of section 7 derives the total from two declarations per column.

- **The largest value.**
  A column whose type has no fixed width (`bytea`, `text`, `jsonb`, `json`, an array) declares the largest value it can hold, in bytes, and what enforces it.
- **The growth of its table.**
  The four kinds of ADR-111 name it: `latest` (one row per key, replaced), `entity` (one row per thing, as long as the thing exists), `retention` (one row per event, request or run, removed by a named rule) and `record` (one row per event, request or run, never removed).
  A table with a fixed number of rows says so.

The derivation, with the proposed thresholds:

| Largest value | Growth of the table | Verdict |
| --- | --- | --- |
| none declared | any | content: the total has no bound |
| any | a fixed number of rows | bounded while value times rows is at most 1 MiB |
| above 8192 bytes | `latest`, `entity`, `retention`, `record` | content: it belongs in the store |
| at most 8192 bytes | `latest`, `entity`, `retention` | bounded |
| at most 8192 bytes | `record` | endless: small values, but the rows never go |

A column nobody examined yet (`unsized`, section 7) is judged as a value of one byte until it is examined: endless in a `record` table without a fixed number of rows, bounded in a table of another kind or of a growth nobody verified.
In a table with a fixed number of rows, of whatever kind, it is bounded while that number is at most 1,048,576 (one byte times the rows is then at most 1 MiB).
That verdict is an assumption and no finding, so a column that holds content can still pass as bounded there.

Why 8192 bytes.
A page of PostgreSQL has 8 KiB, and a row has to fit into one.
PostgreSQL compresses a row above about 2 kB and moves its large values out of line, into a second relation of the same table that is read through its own index in pieces of about 2 kB.
Such a value is still in the database: it counts in the size, the write-ahead log, the backup and the vacuum, and a statement that touches it reads several pages more.
A value above one page can therefore never be a field of a row; it is an object the database stores for somebody else.
A threshold at the 2 kB of the out-of-line storage would be the strict reading; it is not proposed, because signed log entries, wrapped keys and small structured state lie between 2 and 8 KiB and are state, not content.
8192 bytes is also the bound the hub already applies to the sealed content of four event kinds (ADR-111, addendum of 2026-12-15 on event contents).
The per-value threshold is one input of the derivation and not the measure.

### 3. What follows for every endpoint

1. **Live state is answered from the database alone.**
   No request walks the store, lists a directory or scans files.
2. **What a page of history needs in order to be found stays in the database.**
   That is which object, which position, the order and the few fields that are filtered or sorted, as small rows or derived from a key.
   The store is read by direct address only, a bounded number of bytes per request, and it is never searched.
3. **Where that cannot hold for a read of history**, the endpoint gets its own written maximum with its reason, as the response-time rule allows, or the read becomes a background job whose status the Agent API serves.
4. **A move is complete only when the endpoints it touches are measured within their maxima afterwards.**
   A move that makes a call slower than its maximum is not merged.
5. **The small database is itself the performance measure.**
   Fewer and smaller indexes are part of every move; the table of section 6 names which indexes remain.

### 4. What stays in the database although it is sizeable

- **Content that SQL must look into.**
  A value that a statement filters, joins or sorts by stays a column, within the thresholds.
  A body that is stored whole only so that a later statement can read three fields of it does not: the fields become columns and the body goes to the store.
  `github_delivery_raw.body` is the case today.
- **Small signed structures.**
  Log entries, certificates and wrapped keys are state, each within the per-value threshold.

Not decided here are transactional queues: a row that is written in the same transaction as the state it belongs to, carries its payload, and leaves once it is delivered.
Whether such a payload may stay in its row while it waits is open for `runner.outbox` and the guest `journal` (section 8), and this section permits nothing for them.

### 5. The store

Pull request #5846 builds the store for context objects: the bytes of new checkpoints, final archives and logs lie outside the database, and the row keeps reference, hash and state.
It moves no existing row: the pieces already in `context_chunk.ct` leave by the retention of their objects or by a later move, which is not yet ordered.
The archive `context_chunk_removed` is not moved at all, because its rows go after 72 hours; it empties once the live rows hold no piece any more.
The column `ct` goes only with a further change after that.
Every later move uses that store and does not build a second one.
What a move needs beyond it (an append-only layout for history, a read by address and range, its backup) is decided with that move.
Pull request #5835, the final archive of every subagent, builds on #5846 and adds objects, not columns.

### 6. The measured state and the path to 2 GB

Measured in the catalog of the production database on 2027-01-02; GB are 2^30 bytes, a table's total is its rows, its out-of-line data and its indexes.

- The database holds 141.0 GB in 556 tables, 52.8 GB of it in indexes.
- The 10 largest tables hold 131.5 GB, the 20 largest 137.1 GB and the 50 largest 140.2 GB.
- The other 506 tables together hold 0.84 GB, and 405 tables are below 1 MB.
- By the kind ADR-111 gives each table: `retention` 69.8 GB, `record` 67.5 GB, `entity` 2.1 GB, `latest` 1.6 GB.
- `event`: 44.6 GB in 14.5 million rows (rows 19.6, out of line 13.3, indexes 11.7).
- `audit`: 44.3 GB in 27.4 million rows, of which 32.9 GB are indexes on 11.4 GB of rows.
- `context_chunk`: 20.5 GB in about 70,000 rows, nearly all out of line.
- `github_delivery_raw`: 6.5 GB on disk for 17 GB of body bytes, 1,083,824 deliveries in 13 days.
  A body has 17,025 bytes on average, a median of 13,434, a 99th percentile of 48,871 and a maximum of 1,026,397.
  About 85,000 deliveries and 1.0 to 1.8 GB of bodies arrive per day.
  The largest event kinds are `workflow_run` with 6.5 GB, `check_run` 4.7, `pull_request` 2.4, `check_suite` 1.7, `push` 1.2 and `status` 1.0.
  Each of these is a rounded figure, so their sum is not exact; the total is the about 17 GB above.
- `access_decision`: 0.83 GB, of which 775 MB lie out of line in 164,161 rows.
- `attachment_chunk`: 95 MB in 220 rows; monitor parts, request envelopes and attachments are small today.

The order of the moves follows these totals and not the largest single value.

The 50 largest tables, what happens to each and which indexes remain.
The last two columns are a proposal; each move decides its own details.

| Table | GB | Indexes, GB | What happens | Indexes that remain |
| --- | --- | --- | --- | --- |
| `event` | 44.61 | 11.71 | content to the store, history of closed tasks to the store | the primary key and the indexes of open tasks |
| `audit` | 44.29 | 32.87 | history to the store, the chain head stays | the primary key of the rows not yet handed over |
| `context_chunk` | 20.47 | 0.01 | new content to the store (#5846), existing content by retention or a later move | the primary key, small rows stay |
| `github_delivery_raw` | 6.45 | 0.12 | content and history to the store | none, the table goes |
| `row_history` | 4.21 | 0.86 | history to the store, the rows the hub reads stay | those of the hub's own reads of kept rows |
| `context_chunk_removed` | 3.05 | 0.00 | its content empties by its 72 hours once the live rows hold none | as today, small rows stay |
| `metric_sample` | 2.47 | 1.24 | series to the store or the metrics system | none, the table goes |
| `metric_sample_removed` | 2.36 | 0.32 | series to the store or the metrics system | none, the table goes |
| `audit_read_wait` | 1.78 | 0.52 | history to the store | none, the table goes |
| `metric_rollup` | 1.76 | 0.66 | series to the store or the metrics system | none, the table goes |
| `operation` | 1.13 | 0.79 | open operations stay, closed ones to the store | the primary key and the indexes of open operations |
| `access_decision` | 0.83 | 0.03 | content and history to the store | none, the table goes |
| `github_delivery` | 0.77 | 0.26 | history to the store | none, the table goes |
| `metric_latest` | 0.60 | 0.57 | stays as live state, indexes reduced | the primary key |
| `operation_transition` | 0.56 | 0.20 | history to the store | none, the table goes |
| `job_memory` | 0.53 | 0.07 | content and history to the store | none, the table goes |
| `cost_hour` | 0.47 | 0.30 | series to the store or the metrics system | none, the table goes |
| `pr_involvement` | 0.28 | 0.12 | stays as live state, its bound to be set | as today, reviewed |
| `reservation_counter` | 0.23 | 0.13 | stays as live state, its bound to be set | as today, reviewed |
| `runner_usage_entity` | 0.21 | 0.19 | stays as live state, its bound to be set | as today, reviewed |
| `core_check` | 0.20 | 0.10 | history to the store | none, the table goes |
| `subscription_sample` | 0.19 | 0.04 | series to the store or the metrics system | none, the table goes |
| `core_pull_intent` | 0.18 | 0.12 | history to the store | none, the table goes |
| `session_transition` | 0.18 | 0.09 | history to the store | none, the table goes |
| `device_load` | 0.18 | 0.09 | series to the store or the metrics system | none, the table goes |
| `subscription_usage` | 0.16 | 0.09 | series to the store or the metrics system | none, the table goes |
| `context_object_removed` | 0.15 | 0.02 | history to the store | none, the table goes |
| `session` | 0.14 | 0.06 | open sessions stay, ended ones to the store | the primary key and the indexes of open sessions |
| `github_budget_count` | 0.14 | 0.06 | series to the store or the metrics system | none, the table goes |
| `audit_prefix_count` | 0.13 | 0.08 | stays as live state, its bound to be set | as today, reviewed |
| `metric_rollup_2h` | 0.13 | 0.05 | series to the store or the metrics system | none, the table goes |
| `token_usage` | 0.12 | 0.05 | series to the store or the metrics system | none, the table goes |
| `audit_count_open` | 0.12 | 0.08 | stays as live state, its bound to be set | as today, reviewed |
| `dedupe_slot` | 0.11 | 0.07 | stays, bounded by its retention | as today |
| `gh_workflow_run` | 0.10 | 0.06 | stays as live state, its bound to be set | as today, reviewed |
| `attachment_chunk` | 0.09 | 0.00 | content to the store | none, the table goes |
| `core_pull_change` | 0.08 | 0.05 | history to the store | none, the table goes |
| `gh_check_run` | 0.08 | 0.03 | stays as live state, its bound to be set | as today, reviewed |
| `guest_link` | 0.08 | 0.05 | history to the store | none, the table goes |
| `outbox_receipt` | 0.07 | 0.06 | stays, bounded by its retention | as today |
| `cost_day_task_hours` | 0.07 | 0.00 | stays as live state, its bound to be set | as today, reviewed |
| `metric_total` | 0.06 | 0.02 | stays as live state, its bound to be set | as today, reviewed |
| `work_start` | 0.06 | 0.03 | history to the store | none, the table goes |
| `context_object` | 0.05 | 0.01 | stays, bounded by its retention | as today |
| `core_pull_task` | 0.05 | 0.02 | history to the store | none, the table goes |
| `session_figure` | 0.05 | 0.03 | stays as live state, its bound to be set | as today, reviewed |
| `github_call_hour` | 0.04 | 0.02 | series to the store or the metrics system | none, the table goes |
| `task_transition` | 0.04 | 0.01 | history to the store | none, the table goes |
| `task` | 0.03 | 0.03 | stays as live state | as today |
| `audit_piece_window` | 0.03 | 0.00 | history to the store | none, the table goes |

The steps by what they remove at most, so that the sum shows the path:

| Step | Tables | GB today |
| --- | --- | --- |
| 1 | `context_chunk` and its archive: content (new: #5846; existing: retention or a later move) | 23.5 |
| 2 | `event`: content, and the history of closed tasks | 44.6 |
| 3 | `audit`: history, and with it its indexes | 44.3 |
| 4 | `github_delivery_raw`, `access_decision`, `job_memory`: content and history | 7.8 |
| 5 | the other history tables of the 50, `row_history` with 4.2 GB first | 8.4 |
| 6 | the series: metric samples, rollups and hourly counts | 8.0 |
| 7 | `attachment_chunk` | 0.1 |
| Sum | what leaves at most | 136.7 |
| Rest | 17 tables of the 50 that no step names, and the other 506 tables | 4.3 |

What this shows, and what is not known.

- A step counts the whole table, also where small rows stay; for `context_chunk` that is one row per piece, which the table's 20.5 GB do not show apart.
- Moving content out is not enough: 43.5 GB of the database lie out of line and 52.8 GB are indexes, and the rest are rows, most of them history.
- The steps 1 to 7 leave at most 4.3 GB, which is still above the bound.
  3.5 GB of it are tables that stay: `operation` with 1.13 GB (0.79 GB of it indexes), `metric_latest` with 0.60 GB (0.57 GB of it indexes for 128,211 rows), and fifteen more.
  So the bound also needs closed operations and ended sessions out of their tables, and smaller indexes on what stays.
- Not known: what the live rows of `event`, `audit`, `operation` and `session` measure once their history is gone.
  The steps 2 and 3 remove less than the figures above by exactly that amount.
  It is measured before each of those moves is designed, by counting the rows of open tasks and their bytes.
- Not known per column: every figure above is per table.
- The kinds `entity` and `latest` together hold 3.7 GB today, so the live state itself has to shrink; the measurement of section 10 shows where.

Findings this record names and does not decide.

- `audit` carries three times its data in indexes.
  Whether the volume of an index falls under the rule is answered by the bound: indexes count toward the 2 GB.
- The archives `<table>_removed` and the metric samples are sizeable though every value in them is small.
  They are history and series, so they are under point 3 of the rule; whether the series go to the store or to the metrics system is open.

### 7. The guard

`tests/platform/test_column_sizes.py` is a static test without a database; `tests/platform/column_sizes.py` holds the derivation of section 2.

- **The hub.**
  A table file `tests/platform/hub/schema/<table>.json` names under `sizes` the largest value of each column that can hold large data, as `[column, bytes, reason]`.
  The reason starts with `check:` when a CHECK of the schema enforces the bound and with `code:` when the writing code does; a size of `null` with a reason `none:` says that nothing bounds a value.
  The growth of the table is its kind in `agent_hub.storage.bounds.BOUNDS`; `rows` names a fixed number of rows.
  An archive `<table>_removed` declares what its table declares.
- **The runner store.**
  `tests/platform/runner/schema/<table>.json` names every column with its type, and the same keys; `growth` names the kind of the table.
- **Not examined yet.**
  A column nobody examined stands under `unsized` and is judged as a small value until it is examined (section 2).
  The test fixes the number of such columns and of runner tables without a verified growth, so neither number can rise without a change of the test itself.
  Which columns and tables they are it does not fix.
- **The deviations.**
  `tests/platform/column_deviations.json` lists every column whose verdict is content, with what makes it grow and what closes it, and every table that has a column whose verdict is endless.
  A column or table that needs an entry and has none fails, and so does an entry that matches nothing any more.
  Whether a new entry has the decision it needs is for the review.

The numbers with the hub's migrations up to `20270102113500_audit_wait_sign_in_places` taken in.

| | Hub | Runner store |
| --- | --- | --- |
| Tables | 556 and 8 derived archives | 119 |
| Columns that can hold large data | 1,610 | 350 |
| Largest value enforced by a CHECK | 1,141 | 137 |
| Largest value enforced by the writing code | 0 | 0 |
| No bound on a value | 23 | 19 |
| Not examined (`unsized`) | 446 | 194 |
| Column deviations (content) | 45 | 21 |
| Table deviations (rows never go, with a column that can hold large data) | 160 | not judged |
| Tables of kind `record` with fixed-width columns only, not judged and not listed | 22 | not known |
| Tables without a verified growth | 0 | 119 |

How a bound was derived.
Only a CHECK that binds the column in every row counts: a length or octet length, a closed list of values, an anchored pattern of finite width, or the number of elements of an array of a fixed-width type.
A bound in characters counts four bytes per character unless the pattern admits ASCII only.
A CHECK that is marked NOT VALID says so in its reason, because rows older than it were never judged.

How a pull request that adds a column passes.

- It adds the column to the table's file, as before, and one entry under `sizes` of the same file.
- A value of at most 8192 bytes in a table of kind `latest`, `entity` or `retention` passes with that entry alone.
- A new table of kind `record` whose columns all have a fixed width passes without an entry, because the guard does not judge it.
- A larger value, a value without a bound, or a new table of kind `record` with a column that can hold large data fails with a message that names the file and what to do: store the content as an object, give the table a retention, or bring the owner's decision and the entry on the list of deviations.
- A pull request opened before this record meets the guard when it takes `develop` in: it adds the `sizes` entry for its new column that can hold large data, and a new runner table gets its file.
  Every new column of the runner store, also one of a fixed width, needs its line in `tests/platform/runner/schema/<table>.json`, because that file lists every column with its type.
  Two pull requests that add columns to different tables change different files and do not conflict.
- A pull request that moves a column out removes its entries, and the guard fails until it does.
  #5846 is no such case: `context_chunk.ct` stays a column that holds content, so its entries stay until the change that drops it.
- #5846 lets `ct` be empty and adds the columns `size` and `place` to `context_chunk` and its archive; whichever of #5846 and this record merges second brings the file in line.
  The declaration and the two deviations of `ct` stay, and `size` is an integer and needs no entry.
  `place` is a text, and `sizes` of `tests/platform/hub/schema/context_chunk.json` gets `["place", 6, "check: one of 2 values (NOT VALID: rows older than the check are not judged)"]`.

What the guard does not see.

- It fixes the number of the columns under `unsized` and not their names.
  A new column put there in exchange for an examined one leaves the number as it was, and the same holds for a runner table without `growth`; the review checks that.
- Each fixed number is a single number for all tables (`UNSIZED` and `GROWTH_UNVERIFIED` in `tests/platform/test_column_sizes.py`).
  Two pull requests that each lower the same number to the same value merge without a conflict and leave it too high; the test then fails on `develop` with a message that names the number to set.
- A table of kind `record` whose columns all have a fixed width is not judged and not listed, although it falls under the rule: small values whose rows never go.
  The hub has 22 such tables, for example `subscription_usage` and `usage_daily`; the other 152 tables of kind `record` and the 8 archives are the 160 listed ones.
- It takes the kind of a table as `agent_hub.storage.bounds.BOUNDS` names it.
  `context_chunk_removed` has the kind `record` there and is therefore listed among the tables whose rows never go, although the job `storage.context_archive` removes its chunks after 72 hours.
- It trusts the reason of a `code:` bound; the review checks the place it names.
- That a `check:` reason names a column with a CHECK is compared with the migrated schema for the hub only, in `tests/platform/hub/test_schema.py`; what the CHECK says is for the review.
  The 137 `check:` reasons of the runner store are not compared with its constraints: `tests/platform/runner/test_store.py` compares the columns and their types.
- It measures nothing; a declared bound that production exceeds shows only in the measurement of section 10.
- The growth of the runner's tables is not verified, so no runner table has the verdict endless yet.
- The guest journal, the record store, the legacy hub's database and the local store of the agent tool have no guard yet; `journal.body` of the guest is a deviation by content.
- It judges columns; the volume of indexes shows only in the measured size.

### 8. Undecided cases

Each is listed as a deviation until it is decided; none is decided here.

- **`event.ct`.**
  An event must reach its reader within one second by an event path ([E-105](../KONZEPT.md#e-105)), and the endpoints that page through a conversation keep their maxima.
  Whether the sealed content of an event stays in the row while its task is open and moves with the close, or lives in the store from the start with the row as its address, is open.
- **`fleet_answer`.**
  [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) placed the prepared answer of the fleet page in the database so that the request stays within its maximum ([E-101](../KONZEPT.md#e-101)).
  Its rows are replaced, so its total is bounded by the number of answers; its values have no declared bound.
  Whether a declared bound is enough or the prepared bytes move to the store is open.
- **`browser_live` and `request_picture`.**
  Both hold the newest picture of something live and replace it with the next; they are a transport and no storage.
  Whether a transport may pass through a table at all is open.
- **`row_history.old_values`.**
  It exists because the software deletes nothing the hub received ([E-66](../KONZEPT.md#e-66)); section 9 names what a decision on its move has to settle.
- **`audit.detail`.**
  It is part of the hash chain of the audit.
- **`runner.outbox` and the guest `journal`.**
  Both are transactional queues; whether their payload may stay while a row waits, under a declared retention, is open.
- **The series.**
  Whether metric samples and rollups go to the store or to the metrics system is open.

### 9. Existing rules this touches

This record amends one of them now, the bounds per table of ADR-111, and only in the part named there.
It decides nothing else here: what it leaves open needs the owner's decision or an amendment before the move that depends on it, and the points below name what such a decision has to settle.

- **The software deletes nothing the hub received ([E-66](../KONZEPT.md#e-66)).**
  Open is whether the rule can be met by the store instead of by table rows.
  A decision has to settle when a row may leave its table (for example only after the store confirmed the object with its hash) and whether the store is append-only for the software as the keep tables are.
  It also has to settle how the backup covers the store, and how the five reads the hub makes of kept rows (`agent_hub.storage.history`) keep an indexed path.
- **The append-only audit chain and its verification.**
  Each audit row carries the hash of the one before it, and the anchor and the verification read the chain.
  A decision has to settle how the chain stays verifiable once rows lie in the store, and what the database keeps of it, for example the head, the anchors and the counts.
- **Reads of history through the Agent API.**
  Every endpoint that pages through events, audit rows or deliveries keeps its maximum, by the principles of section 3.
- **The bounds per table of ADR-111.**
  The kind `record` means a table that is kept by decision.
  Amended now: every column that can hold large data declares its largest value, and a table of kind `record` with such a column is listed as a deviation.
  Left open: whether a record kept by decision moves to the store; that needs the decision of each move, and until then the table keeps its kind and its rows.
- **The backup.**
  The backup exports the database.
  A decision has to settle how the backup, the restore and the restore test cover the database and the store together once history lies in the store.
- **The hub stores no copies of code ([E-67](../KONZEPT.md#e-67)).**
  It is unchanged: the store holds what the database held, nothing new.

### 10. Measurement and alert, as pull requests of their own

- **Bytes per column.**
  A background job of the hub measures, per column that can hold large data, its bytes in total, its largest value and its rows, in bounded steps that never run inside a request.
  It stores the figures as small rows, and an endpoint of the Agent API serves them within its maximum.
  The guard then compares what a file declares with what was measured.
- **The alert at the bound.**
  `agent_hub_database_bytes` exists, and `agent_hub.alerts.rules` already judges its growth per day.
  Proposed is one more rule on the same figure: it fires while the database is above a ceiling.
  The ceiling starts at the measured size and is lowered by each merged move to the size measured after it, until it is 2 GB and stays there; it is never raised.
  A second rule per table on `agent_hub_table_bytes` names the table that grew past its own ceiling.

### 11. The order of the moves

1. Context objects: new ones go to the store with #5846, then the final archive of every subagent (#5835) builds on top of it.
   The move of the existing pieces is a step of its own after #5846 and not yet ordered; what the retention removes before it need not move.
2. `github_delivery_raw`: the fields later statements read become columns, the body goes to the store.
   It is the largest column that is never deleted, it is plaintext, and it decides nothing of section 8 or 9.
3. `event`, once its case of section 8 is decided.
4. `audit` and `row_history`, once section 9 is decided for them.
5. `access_decision`, `job_memory` and the other history tables of section 6.
6. The series.
7. Closed operations and ended sessions, and the indexes of what stays.
8. The runner store and the guest journal.

Pull requests that already bound or shrink such data stay valid and are not replaced: #5350, #5344, #5339, #5305, #5258 and #5717.

## Amendments to earlier records

- [ADR-111](111-bounded-hub-storage.md) section 4: a bound per table is no longer enough.
  Every column that can hold large data declares its largest value, and a table of kind `record` with such a column is listed as a deviation of this rule.
  Whether a record kept by decision moves to the store is left to the decision of each move (section 9).
- [ADR-072](072-session-context-resume.md) section 5: where the bytes of a new context object lie is decided by pull request #5846; the existing pieces stay in their rows until their retention or a later move.
- [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md): unchanged; its stored answers are the undecided case `fleet_answer` of section 8.

## Consequences

- A new column that can hold large data declares its size in the pull request that adds it.
- The list of deviations is long on the day of this record: 45 columns and 160 tables of the hub, 21 columns of the runner store.
  It is the work list of the rule and not a list of permissions.
- 446 columns of the hub and 194 of the runner store are not examined; most are identifiers, states and labels without a CHECK, and some will turn out to be content and move to the deviations.
- The bound of 2 GB is not reached by the moves listed here alone; section 6 names the gap and what is not known.

## Deviation from DESIGN.md

None.
