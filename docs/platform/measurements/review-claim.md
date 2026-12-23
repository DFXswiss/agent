# `POST /v1/device/operations` of a review comment at production volume: the ADR-1191 measurement of #1842 (2026-12-19)

#1842 changes the statements of check H3b of the registration (`agent_hub.operations.reviews.claim`): a new advisory lock `pg_advisory_xact_lock(CLAIM_LOCK, hashtext(<workgroup>/<pull request>/<head>/<kind>))`, a new read of `hub.review_claim` LEFT JOIN `hub.operation`, and the `INSERT ... ON CONFLICT` keyed on the new `model` column.
[ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) section 6 asks for the figures of the changed call at a volume like production's.

Result: none of the 1,000 measured registrations on #1842's head and none of the 700 on the commit before took longer than 100 ms, and no statement did; the slowest on the head took 31.3 ms.
The three statements of the claim take together about 0.15 ms at the median (lock 0.04 ms, read 0.05 to 0.06 ms, insert 0.07 ms), and the median registration is 0.07 ms slower than before (4.47 to 4.54 ms).
The new lock never waited longer than 0.43 ms: two registrations of the same workgroup are already serialized before the claim (below, "The lock").
No code changes.

## Setup

- A work VM of the platform with 2 CPUs and 3.8 GiB (Ubuntu 24.04, Python 3.12), PostgreSQL 16.16 in the same VM with its defaults (`shared_buffers` 128 MB, `fsync` and `synchronous_commit` on), WAL kept small for the disk (`wal_level = minimal`, `max_wal_size = 256MB`).
- Head `9ae49da` of #1842 and its base `develop` `8f40263`, each in its own clone, measured by the same script [review-claim/measure_review_claim.py](review-claim/measure_review_claim.py), which adapts to the commit (the model only where `ReviewFacts` has it).
- The method of `tests/platform/hub/volume/test_hub_calls_at_volume.py`:
  - the hub's app with the operations suite's devices and signed requests, its pool at production's size (10 connections);
  - the hub's own recording (`agent_hub.http.timing`): each request from the hub's outermost middleware to the last body message of its answer, each statement on the pool's connections with its owner;
  - fresh figures before each request; after it the route's longest request and every statement shape it owned;
  - the test client's own time is not in the figures, and no server queue (uvicorn) is in front of the app.
- Every request is checked for its answer (`accepted`, or `rejected` with `review_duplicate`), so each case took the path it names.

The database, filled before the measurement (superuser, `session_replication_role = replica`):

| Table | Rows | Basis |
|---|---|---|
| `hub.operation` | 2,000,001 | 80 days of production's rate (below) |
| `hub.review_claim` | 200,501 | Far above production's claims (below) |
| `hub.audit` | 12,000,024 | Production's 12 million (`scene.py`, `PRODUCTION`) |

- `hub.operation`: production had about 25,000 operations a day in the workgroup DFX (`hub-db-size-2026-12-12.md` section 1.1) and the table below 0.2 GB on 2026-12-12; 2 million is 80 days of that rate.
  The rows are 50 per task, a tenth in the measured workgroup, 20 workgroups, all `succeeded`.
- `hub.review_claim`: the table exists since 2026-12-14 and gets at most one row per review comment, far fewer than the operations.
  The rows are 200,000 on the seeded `github.comment` operations (models mixed, `model_read` mixed, a tenth released), 500 more of other heads of the measured pull request, and one or two per measured head (below).
- `hub.audit`: production's 12 million (`tests/platform/hub/volume/scene.py`, `PRODUCTION`); every registration appends to it.

`VACUUM ANALYZE` after the fill.

## Cases

300 measured registrations of `github.comment` each after 20 warm-up ones, every one a Review 2 (`defects` 1, `blocks_merge` false) of the measured pull request at a head of its own:

- A: posted reviews of other results (`defects` 0 and 2; on the head with models of another model), a claim of another result on the head: accepted; the lock, the read and the insert run (before #1842: the insert alone).
- C: A's review again while A's claim is live: refused by the claim (`review_duplicate`); the lock and the read run (before #1842: the insert that meets the conflict).
- B (head only): the owed Review 2 of the policy model next to a claim of the same result whose model was never recorded (`model_read` false) and whose operation succeeded a day ago (past `SETTLED`), a posted review of another model: accepted; the read follows the claim to its operation through the primary key of `hub.operation`.
- Pair: 50 times two registrations of the same pull request, head, kind and result from two sessions of two tasks of the workgroup at the same moment (a barrier): one accepted, one refused; the figures are those of the slower one.

## Results

Max is the bound of ADR-1191; median (p50) and p95 are reporting aids.
Over 100 ms, requests and statements: 0 in every case of both commits.

| Case | Commit | Request p50 / p95 / max ms | Lock p50 / max ms | Read p50 / max ms | Insert p50 / max ms |
|---|---|---|---|---|---|
| A accepted | before (`8f40263`) | 4.47 / 6.10 / 94.72 | - | - | 0.06 / 0.14 |
| A accepted | #1842 (`9ae49da`) | 4.54 / 6.34 / 30.10 | 0.04 / 0.43 | 0.05 / 0.15 | 0.07 / 0.15 |
| C refused by the claim | before | 4.49 / 4.70 / 31.61 | - | - | 0.06 / 0.08 |
| C refused by the claim | #1842 | 4.52 / 5.10 / 30.15 | 0.04 / 0.07 | 0.05 / 0.15 | - |
| B owed Review 2, unrecorded settled claim | #1842 | 4.66 / 5.20 / 31.25 | 0.04 / 0.06 | 0.06 / 12.32 | 0.07 / 0.27 |
| Pair at once (slower of two) | before | 7.47 / 10.16 / 12.25 | - | - | 0.05 / 0.13 |
| Pair at once (slower of two) | #1842 | 7.13 / 10.61 / 11.59 | 0.02 / 0.07 | 0.05 / 0.28 | 0.05 / 0.16 |

- The maxima of 30 to 95 ms are single stalls of the machine's disk in statements #1842 does not change:
  - the slowest request before #1842 (94.72 ms) spent 89.7 ms in one `COMMIT`;
  - the slowest on the head (31.25 ms, case B) spent 11.5 ms in a `COMMIT` and 12.3 ms in the claim read of the same request, whose plan reads 11 buffers in 0.03 ms (below), so that read waited for the same stall;
  - the maxima of about 30 ms of cases A and C on the head spent about 25 ms in the `INSERT INTO hub.audit`;
  - that of case C before #1842 (31.61 ms) spent 3.2 ms in statements and the rest in the hub's process.
- The claim's statements take together about 0.15 ms at the median and 0.2 ms at the p95 on the head, against the insert's 0.06 ms before: about 0.1 ms more per registration of a review comment, inside the spread of the whole request (p50 4.47 to 4.54 ms in case A, 4.49 to 4.52 ms in case C).

## Plans

`EXPLAIN (ANALYZE, BUFFERS)` on the filled database (head):

- The read with a known model: `Limit -> Nested Loop Left Join -> Index Scan using review_claim_live on review_claim` (index condition on workgroup, tag, head, kind and defects; `blocks_merge` and the model as a filter) `-> Index Scan using operation_pkey on operation` (`id = c.operation_id`); 11 shared buffers hit, 0.033 ms.
- The read with an unknown model: `Index Only Scan using review_claim_live`, no join (the planner drops the unused LEFT JOIN of a unique key); 5 buffers, 0.005 ms.
- The insert: `Insert on review_claim`, `Conflict Arbiter Indexes: review_claim_live`, 22 buffers, 0.099 ms (before #1842: 41 buffers, 0.075 ms).
- `hub.operation` by its key: `Index Scan using operation_pkey`, 4 buffers, 0.009 ms.

No sequential scan; the read touches at most the rows of one pull request, head, kind and result in the partial index of live claims and one operation by its key, whatever the size of either table.

## The lock

`CLAIM_LOCK` is taken inside the registration's transaction (`agent_hub.operations.register.register`), after two locks that every registration already holds until its commit: the row lock of the workgroup's `hub.scope_head` (`append_events` stores the `operation.params` event, `SELECT ... FOR UPDATE`) and the global `AUDIT_LOCK`.
The key of `CLAIM_LOCK` contains the workgroup, so two registrations that compete for it already wait for each other at `AUDIT_LOCK` and at the `hub.scope_head` row before either reaches the claim: in the pairs the wait showed in the `hub.scope_head` statements (up to 2.2 ms), and the lock statement took at most 0.07 ms.
`reviews.claim` has no other caller.
So the new lock adds no wait of its own to the call; the waits for `AUDIT_LOCK` and the `hub.scope_head` row without a `lock_timeout` exist before #1842 and are places of ADR-1191 section 9.

## Reproduce

In a work VM (Ubuntu 24.04; 2 CPUs for the figures above, one core today), PostgreSQL 16 with the superuser password `bench`, the repository's Python in `/root/venv` (`pip install -e ".[platform,hub,platform-test]"`), a clone of the commit in `/root/pr`, run as an unprivileged user:

```bash
cp docs/platform/measurements/review-claim/measure_review_claim.py \
  tests/platform/hub/operations/test_zz_review_claim_volume.py
AGENT_HUB_TEST_POSTGRES=postgresql://postgres:bench@127.0.0.1:5432/postgres BENCH_OUT=/tmp/head.json \
  /root/venv/bin/python -m pytest -p no:cacheprovider -m volume -x -q -s \
  tests/platform/hub/operations/test_zz_review_claim_volume.py
```

For the commit before #1842, the same in its own clone with `PYTHONPATH=<clone>/src:<clone>` in front.
The fill takes about five minutes on two cores (the audit rows four and a half), the measurement under a minute; the volumes and counts can be set with `BENCH_OPERATIONS`, `BENCH_CLAIMS`, `BENCH_AUDIT`, `BENCH_RUNS` and `BENCH_PAIRS`.
The figures above were taken with `BENCH_AUDIT=12000000`.
A work VM now has one core, 2 GiB RAM and 15 GiB disk ([ADR-2054](../adr/2054-every-work-vm-has-one-core-test-run-included.md)), about 7 GiB of it free: the 12 million audit rows do not fit there (`DiskFull` during their fill, also with the WAL settings above, run of 2026-12-23), so the script declares one core and 2 GiB and its default is `BENCH_AUDIT=2000000`.
A repetition at production's audit volume needs a host with more free disk.
