# `POST /v1/device/outbox`: where the time of a push goes, at a volume like production's

[ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) bounds every single push at 100 ms and asks for its figures at a volume like production's (section 6).
Known before this measurement: one push of 8 items took 123.1 ms on 2 cores, 93.0 ms of it in 46 statements; the time of the single statements was never recorded.

No figures of this measurement exist yet; they are entered here from its first run, every push of it.

## Method

[outbox-push/measure_outbox_push.py](outbox-push/measure_outbox_push.py) with the rows of [outbox-push/outbox_push_seed.py](outbox-push/outbox_push_seed.py):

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

Known counts of production, with their source:

| Table | Rows | Source |
|---|---|---|
| `hub.event` | 5,770,000 | [hub-db-size-2026-12-12.md](hub-db-size-2026-12-12.md) section 1, 2026-12-12 |
| `hub.metric_sample` | 2,580,000 | [V2.md](../hub-call-inventory/V2.md), production's row counts |
| `hub.metric_latest` | 303,000 | the same |

ADR-538 names one scope of 11,800,000 events on 2026-12-16, which does not fit the first figure; which of the two holds today is not known.

Assumed, because no source in the repository names production's count:

| Table | Rows |
|---|---|
| `hub.session`, `hub.usage_counter`, `hub.session_access` | 300,000 each |
| `hub.task` | 100,000 |
| `hub.reservation_counter` | 1,200,000 |
| `hub.cost_hour` | 3,000,000 |
| `hub.token_usage` | 900,000 |
| `hub.usage_daily` | 36,500 |
| `hub.outbox_receipt` | 30,000 (one hour of receipts) |
| `hub.request_nonce` | 20,000 (600 seconds of requests) |
| `hub.market_price` | 1,000 |

How the scene differs from production:

- The whole scene needs about 6.5 GB, and a test VM may have less free.
  `BENCH_EVENT` then lowers the number of events alone; the report prints the rows it really held.
- Half of the events lie in the measured workgroup's scope.
- The sealed text and the header of the seeded events are minimal, so the table is smaller on the disk than production's.
- The measured session has no row in `hub.session_access`, as in the test the route's figure comes from.
- The tables of devices, organizations and rights hold the few rows of the test's scene.

## Run it

Copy both files into `tests/platform/hub/outbox/`, start PostgreSQL 16 with `shared_preload_libraries=pg_stat_statements` and `pg_stat_statements.track_planning=on`, then:

```bash
python -m pytest -c tests/platform/pytest.ini --confcutdir=tests/platform --import-mode=importlib \
  -p no:cacheprovider -n 0 -s -m timing tests/platform/hub/outbox/measure_outbox_push.py
```

`BENCH_ROUNDS` sets the rounds, `BENCH_OUT` the file of the report and `BENCH_<TABLE>` the rows of a table.
The test ends red when a statement of the hub took longer than 100 ms (`statement_budget.py`); the report is written before that.
