# `POST /v1/device/outbox`: where the time of a push goes, at a volume like production's

[ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) bounds every single push at 100 ms and asks for its figures at a volume like production's (section 6).
Known before this measurement: one push of 8 items took 123.1 ms on 2 cores, 93.0 ms of it in 46 statements; the time of the single statements was never recorded.
That push ran beside a busy interpreter, by the code that measured it: `scripts/measure_response_time.py` enters the newest answer of `test_early_items.py`'s timing test, which ends with the busy thread on.

## Figures before the repair

Run `tr-30a8840f9091` on 2026-12-25, 2 cores, hub code of `develop`, all 11,765,396 events seeded.
Every push of it, slowest first in each case: [outbox-push/before-2026-12-25.txt](outbox-push/before-2026-12-25.txt).

| Case | Pushes | Over 100 ms | Slowest (ms) | In statements | Outside | Wait for a connection | Wait for a thread | Collector | Largest statement |
|---|---|---|---|---|---|---|---|---|---|
| 8 items, idle | 40 | 0 | 40.7 | 34.5 | 6.2 | 0.1 | 0.3 | 0.1 | 13.4 |
| 8 items, busy interpreter | 40 | 27 | 161.6 | 131.0 | 30.5 | 0.1 | 10.7 | 0.5 | 21.2 |
| 24 items, idle | 20 | 0 | 86.9 | 78.9 | 7.9 | 0.1 | 0.4 | 14.5 | 19.5 |
| 24 items, busy interpreter | 20 | 20 | 189.1 | 162.7 | 26.5 | 0.1 | 2.3 | 17.0 | 36.7 |
| Copy of 24 items, idle | 20 | 0 | 17.6 | 1.7 | 15.9 | 0.0 | 6.7 | 0.1 | 0.5 |
| Copy of 24 items, busy interpreter | 20 | 0 | 77.5 | 12.4 | 65.1 | 0.1 | 30.8 | 0.1 | 8.7 |

- Each row shows one push, the slowest of its case; the waits and the collector lie inside its two parts and are not added to them.
- No single statement took over 100 ms; the largest of all pushes took 42.1 ms.
- Every push that is no copy runs 46 statements, with 8 items and with 24.
- Beside the busy interpreter the statements alone take over 100 ms in 10 of the 40 pushes of 8 items and in all 20 of 24 items.
  The time outside them reaches at most 48.6 ms.
- On an idle hub none of the 60 pushes took over 100 ms at this volume.
- Both statements on `hub.event` keep one plan at 2.9, 5.9 and 11.8 million rows; the last is the full number, so no estimate is needed for it.

What this run does not show:

- **Which statement and which gap took the time.**
  The script took every push for a copy, because it looked for the receipts' insert at the start of a statement that begins with `WITH`.
  So the file calls all pushes `copy` and holds no statement by statement part; a push with 46 statements is an original, one with 6 a copy.
  The script is corrected.
- **Whether a statement waited in PostgreSQL or in the hub's process.**
  PostgreSQL's own times belong to the missing part.
- That the hub waits for the interpreter after each statement is therefore an assumption: the same statements take far longer beside the busy thread, which also occupies one of the two cores.

## Method

[outbox-push/measure_outbox_push.py](outbox-push/measure_outbox_push.py) with the rows of [outbox-push/outbox_push_seed.py](outbox-push/outbox_push_seed.py), measured at the largest number of events:

- The hub's own recording (`agent_hub.http.timing`): each request to the last body message of its answer, each statement with its begin and end under the request that owns it.
- So each push splits without a remainder into its statements and the gaps before, between and after them; the gaps are the hub's process.
- Also per push: its wait for a connection, its wait for a worker thread and the pauses of the garbage collector inside it.
- Beside the hub's time of a statement stands PostgreSQL's own largest time for that statement in the same case (`pg_stat_statements`, planning included; the flush of a commit is not in it).
  A statement that is slow in the hub and fast in PostgreSQL waited in the hub's process or for its transport, not for the database.
- The served hub's pools (`open_served_pool`, 10 warmed connections for device calls) and its executor (`TimedExecutor`).
- The test client runs in the hub's process and shares its interpreter, as in `scripts/measure_response_time.py`.
- Every push is reported, slowest first.

## Cases

Each case runs on an idle hub and beside a thread that holds the interpreter 85 % of the time, 20 rounds each:

| Case | Items of a push | Why |
|---|---|---|
| Two devices at once | 2 events, 4 `runtime`, 1 `metrics`, 1 `usage` | The push `scripts/measure_response_time.py` measures |
| One device and its copy | The same and 16 `runtime` items | The slowest so far: 205.8 ms beside a busy interpreter |

## Volume

Production's row counts, read on 2026-12-25 at 01:38 CET.
They are planner estimates (`reltuples`), not exact counts:

| Table | Rows |
|---|---|
| `hub.event` | 11,765,396 (31 GB) |
| `hub.session` | 42,192 |
| `hub.usage_counter` | 39,710 |
| `hub.session_access` | 22,550 |
| `hub.task` | 3,004 |
| `hub.reservation_counter` | 475,742 |
| `hub.cost_hour` | 617,333 |
| `hub.token_usage` | 242,185 |
| `hub.usage_daily` | 31 |
| `hub.outbox_receipt` | 72,325 |
| `hub.request_nonce` | 22,522 |
| `hub.metric_sample` | 404,161 |
| `hub.metric_latest` | 29,593 |
| `hub.market_price` | never analysed, 48 kB in total, so very few |

- The largest single scope holds about 99.5 % of the events by production's statistics (`pg_stats`), so about 11.7 million.
  The scene gives this scope to the measured workgroup.
- Every table but `hub.event` is seeded with exactly these counts; `hub.market_price` keeps the rows of the migrations.
- All events are seeded where the disk holds them, as in the run above; else `BENCH_EVENT` lowers their number.
  The report prints the number used.

How the scene differs from production:

- Fewer events where the disk does not hold all; each session that has events has as many as production has on average (278), so fewer sessions have some.
- The sealed text and the header of the seeded events are minimal: about 0.75 kB an event with its indexes, against about 2.6 kB in production (31 GB over all rows; assumed to include the indexes).
- So more of the table fits into memory than in production; what a read from the disk costs there is not shown.
- The kinds of the events, the 100 devices, the 60 further scopes and the times of all rows are assumed.
- The measured session has no row in `hub.session_access`, as in the test the route's figure comes from.
- The tables of devices, organizations and rights hold the few rows of the test's scene.

## Plans of the statements on `hub.event`

Because fewer events may be seeded than production has, [outbox-push/outbox_push_plans.py](outbox-push/outbox_push_plans.py) shows for every statement of a push that reads or writes `hub.event` which plan it gets, seeded and at full size, side by side.

1. **Run at three sizes** - a quarter, a half and all of the seeded events, `VACUUM (ANALYZE)` after each.
   Each statement runs under `EXPLAIN (ANALYZE, BUFFERS)` with its real parameters, on the push's own connection and in its transaction, and is undone before the push goes on.
   These pushes are not part of the measured ones.
2. **Estimated for the full size** - the same statement under `EXPLAIN` with the statistics raised to 11,765,396 rows: `reltuples` of the table and its indexes and the distinct sessions in `pg_statistic`, in a transaction that is rolled back.
   The share of the largest scope needs no change, it is seeded as in production.
3. **Without parameter values** - `EXPLAIN (GENERIC_PLAN)` at both sizes, because PostgreSQL may use that plan for a statement the hub has prepared.
4. **The distance to the next plan** - the cost of the cheapest plan without an index, for a read.

What this proves:

- The plan each statement really had at three sizes, and how its cost and its pages grow between them.
- That the planner keeps the plan when it expects production's number of rows.

What it does not prove:

- Step 2 is an approximation.
  PostgreSQL takes the pages of a table and the height of its indexes from the files, not from the catalog, so both stay those of the seeded size.
  The table is then priced too small, which favours a scan of the whole table; an index plan that wins all the same wins at full size as well.
  An index can be one level higher at full size, one more page per lookup; the report prints the levels at each seeded size.
- Between two indexes of the table the choice rests on estimates alone, because neither the pages nor the levels are those of the full size.
- Production's own statistics of the other columns are not copied, so a plan that depends on them can differ there.
- A plan says which pages are read, not whether they lie in memory.

## Run it

Start PostgreSQL 16 with `shared_preload_libraries=pg_stat_statements` and `pg_stat_statements.track_planning=on`, then copy the three files and run the first one.
Its copy must be named `test_*.py`: `tests/platform/timing_guard.py` stops a run whose tests marked `timing` lie in another file.

```bash
cp docs/platform/measurements/outbox-push/outbox_push_*.py tests/platform/hub/outbox/
cp docs/platform/measurements/outbox-push/measure_outbox_push.py tests/platform/hub/outbox/test_measure_outbox_push.py
python -m pytest -c tests/platform/pytest.ini --confcutdir=tests/platform --import-mode=importlib \
  -p no:cacheprovider -n 0 -s -m timing tests/platform/hub/outbox/test_measure_outbox_push.py
```

`BENCH_ROUNDS` sets the rounds, `BENCH_OUT` the file of the report and `BENCH_<TABLE>` the rows of a table.
The test ends red when a statement of the hub took longer than 100 ms (`statement_budget.py`); the report is written before that.
