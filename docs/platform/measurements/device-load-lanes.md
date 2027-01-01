# The mixed device load with and without the worker lanes

Measured 2026-12-31 at develop 1952a17 with `docs/platform/measurements/device-load/run.sh` in an 8-core test VM with a PostgreSQL of its own (run tr-afd050352cc7).
The script sends one hub process the device requests of production per minute (phase `1`) and twice as many (phase `2`).
`lanes` is the hub as it is: reports (`POST /v1/device/outbox`) and work starts (`POST /v1/device/work-start`) have worker lanes of their own (`agent_hub.http.timing.REPORT_ROUTE` and `START_ROUTE`, the lane of the work starts since #4805).
`one-lane` is the same hub with `--one-lane`: their work shares the device lane.
On 8 cores the hub with the lanes has 12 device threads, 12 report threads and 6 start threads; with one lane the 12 device threads do all of it.
Both variants share the device pool of ten database connections (`agent_hub.db.pool.DEVICE_POOL_MAX`).

    bash docs/platform/measurements/device-load/run.sh --title lanes --phases 1 2
    bash docs/platform/measurements/device-load/run.sh --title one-lane --one-lane --phases 1 2

All times are in ms.
`thread` and `connection` are the mean wait for a worker thread and for a database connection.
`Longest thread` and `Longest connection` are the longest single wait of whichever request had it.
`Longest db` is no wait: it is the largest sum of the statements of one request.
`Over 100 ms` counts the requests above the one value the script compares every request with (`BUDGET_MS` of `docs/platform/measurements/device-lane/measure.py`).
It is a comparison value of this measurement and not the maximum response time of a call: those are kept per endpoint and per statement, and this note checks none of them.

## Phase 1: the requests of production

| Call | Variant | Requests | Over 100 ms | Median | p99 | Slowest | thread | connection | Longest thread | Longest connection | Longest db |
|---|---|---|---|---|---|---|---|---|---|---|---|
| all | lanes | 4108 | 16 | 7.6 | 65.7 | 157.1 | 0.5 | 0.1 | 8.1 | 3.2 | 127.1 |
| all | one-lane | 4108 | 29 | 7.8 | 87.0 | 153.7 | 0.5 | 0.1 | 8.6 | 3.7 | 131.2 |
| outbox | lanes | 1176 | 15 | 12.5 | 109.9 | 157.1 | 0.7 | 0.1 | 5.4 | 3.2 | 127.1 |
| outbox | one-lane | 1176 | 25 | 12.4 | 116.3 | 153.7 | 0.8 | 0.1 | 8.6 | 2.3 | 131.2 |
| work-start | lanes | 368 | 0 | 5.9 | 73.6 | 95.9 | 0.5 | 0.1 | 5.2 | 2.7 | 73.8 |
| work-start | one-lane | 368 | 1 | 5.8 | 85.7 | 100.5 | 0.5 | 0.1 | 3.8 | 3.1 | 92.2 |
| pull | lanes | 1511 | 0 | 4.2 | 31.9 | 53.7 | 0.3 | 0.1 | 8.1 | 2.9 | 33.6 |
| pull | one-lane | 1511 | 0 | 4.2 | 40.7 | 62.1 | 0.3 | 0.1 | 4.3 | 3.7 | 51.2 |
| chunks | lanes | 407 | 0 | 9.4 | 59.2 | 79.7 | 0.5 | 0.1 | 2.8 | 1.3 | 51.7 |
| chunks | one-lane | 407 | 0 | 9.7 | 75.1 | 96.3 | 0.6 | 0.1 | 7.5 | 0.9 | 67.5 |
| github-events | lanes | 406 | 0 | 2.7 | 21.8 | 34.6 | 0.3 | 0.1 | 4.1 | 1.7 | 17.4 |
| github-events | one-lane | 406 | 0 | 2.6 | 26.7 | 42.1 | 0.4 | 0.1 | 4.0 | 1.0 | 21.0 |
| github-budgets | lanes | 83 | 1 | 13.3 | 104.7 | 104.7 | 0.6 | 0.1 | 2.6 | 1.1 | 88.0 |
| github-budgets | one-lane | 83 | 3 | 12.8 | 112.0 | 112.0 | 0.6 | 0.1 | 3.9 | 1.6 | 95.7 |
| core-pulls | lanes | 70 | 0 | 4.0 | 31.9 | 31.9 | 0.4 | 0.1 | 2.1 | 0.4 | 16.4 |
| core-pulls | one-lane | 70 | 0 | 4.0 | 30.7 | 30.7 | 0.4 | 0.1 | 2.1 | 0.7 | 19.1 |
| pr-watch | lanes | 49 | 0 | 7.9 | 32.5 | 32.5 | 0.4 | 0.1 | 2.5 | 0.6 | 22.7 |
| pr-watch | one-lane | 49 | 0 | 7.4 | 32.4 | 32.4 | 0.3 | 0.1 | 1.9 | 0.4 | 23.3 |
| state | lanes | 38 | 0 | 10.5 | 67.3 | 67.3 | 0.2 | 0.1 | 0.7 | 0.1 | 49.4 |
| state | one-lane | 38 | 0 | 11.2 | 33.0 | 33.0 | 0.2 | 0.1 | 0.6 | 0.1 | 27.6 |

- The hub used 45 % of a core with the lanes and 46 % with one lane.
- No request waited longer than 8.6 ms for a thread or 3.7 ms for a connection in either variant.
- Of the requests over 100 ms, 15 of 16 are reports with the lanes and 25 of 29 with one lane; the others are GitHub budgets (1 and 3) and one work start at 100.5 ms.
  The table does not say where the time of these requests went: `Requests` and `Over 100 ms` are counts, and `Median`, `p99` and the two means are taken over all requests of the call.
  `Slowest` and each `Longest` column are maxima independent of each other, each the largest value of whichever request had it, so the table pairs none of them with the slowest request or with any request over 100 ms.
  The 127.1 ms and 131.2 ms of `Longest db` are the largest sum of the statements of one report, not the time of one statement and not a value of each report over 100 ms.
- Every report was accepted (1176 answers 200) in both variants.

## Phase 2: twice the requests of production

| Call | Variant | Requests | Over 100 ms | Median | p99 | Slowest | thread | connection | Longest thread | Longest connection | Longest db |
|---|---|---|---|---|---|---|---|---|---|---|---|
| all | lanes | 8212 | 6050 | 133.6 | 327.3 | 498.6 | 6.9 | 61.2 | 230.8 | 184.2 | 200.8 |
| all | one-lane | 8212 | 4495 | 107.9 | 342.9 | 523.7 | 26.7 | 15.2 | 216.1 | 65.5 | 248.2 |
| outbox | lanes | 2332 | 2140 | 214.3 | 332.1 | 498.6 | 1.9 | 53.3 | 12.1 | 177.6 | 195.2 |
| outbox | one-lane | 2332 | 2140 | 209.6 | 404.6 | 523.7 | 30.5 | 12.3 | 216.1 | 62.1 | 248.2 |
| work-start | lanes | 718 | 584 | 130.8 | 233.5 | 303.0 | 1.6 | 67.3 | 30.4 | 179.7 | 80.0 |
| work-start | one-lane | 718 | 516 | 118.9 | 246.6 | 323.5 | 35.4 | 16.7 | 170.6 | 65.5 | 107.8 |
| pull | lanes | 3058 | 1843 | 108.9 | 255.4 | 357.3 | 7.1 | 62.1 | 142.8 | 184.2 | 65.6 |
| pull | one-lane | 3058 | 774 | 80.3 | 171.7 | 226.3 | 20.5 | 16.3 | 123.8 | 61.1 | 79.6 |
| github-events | lanes | 819 | 356 | 95.2 | 261.4 | 320.1 | 11.0 | 66.8 | 158.8 | 162.5 | 31.1 |
| github-events | one-lane | 819 | 89 | 62.4 | 152.7 | 191.3 | 22.5 | 16.4 | 142.5 | 46.6 | 28.7 |
| chunks | lanes | 807 | 753 | 156.3 | 372.1 | 477.0 | 16.9 | 65.5 | 230.8 | 170.4 | 95.1 |
| chunks | one-lane | 807 | 696 | 134.7 | 295.9 | 329.2 | 33.8 | 16.3 | 179.6 | 47.8 | 131.7 |
| github-budgets | lanes | 172 | 171 | 204.4 | 451.6 | 485.4 | 17.1 | 68.2 | 207.9 | 177.8 | 200.8 |
| github-budgets | one-lane | 172 | 170 | 187.3 | 398.2 | 410.7 | 40.0 | 17.2 | 177.6 | 45.6 | 223.8 |
| core-pulls | lanes | 129 | 66 | 101.5 | 211.1 | 232.8 | 9.7 | 68.6 | 99.0 | 164.0 | 23.7 |
| core-pulls | one-lane | 129 | 18 | 69.4 | 145.2 | 149.8 | 22.4 | 17.0 | 82.4 | 42.3 | 36.4 |
| pr-watch | lanes | 98 | 59 | 110.6 | 329.2 | 329.2 | 15.3 | 65.7 | 160.2 | 140.4 | 20.3 |
| pr-watch | one-lane | 98 | 14 | 79.6 | 160.3 | 160.3 | 24.7 | 15.8 | 80.4 | 37.4 | 23.2 |
| state | lanes | 79 | 78 | 232.6 | 395.1 | 395.1 | 10.0 | 68.2 | 79.1 | 127.9 | 179.7 |
| state | one-lane | 79 | 78 | 207.9 | 409.5 | 409.5 | 24.5 | 16.4 | 73.5 | 36.7 | 175.4 |

- The hub's process used 123 % of a core with the lanes and 127 % with one lane, and most requests are over 100 ms in both variants.
  The figures alone do not say where the ceiling of the one process is.
- With the lanes a report or a work start hardly waits for a thread (mean 1.9 ms and 1.6 ms, longest 12.1 ms and 30.4 ms); with one lane it waits a mean of 30.5 ms and 35.4 ms and up to 216.1 ms and 170.6 ms.
- With the lanes the wait moves to the database connection: a mean of 61.2 ms per request and up to 184.2 ms, against 15.2 ms and 65.5 ms with one lane.
  More threads work at once on the same pool of ten connections.
- Every call that is neither a report nor a work start had a higher median and at least as many requests over 100 ms with the lanes in this run, the pulls for example (median 108.9 ms against 80.3 ms, 1843 against 774 over 100 ms).
  The p99 and the slowest request of the state call were lower with the lanes (395.1 ms against 409.5 ms).
- The reports over 100 ms are 2140 of 2332 in both variants; the run's output shows the same number twice, with different medians.
- Reports refused: with the lanes 23 with 429 and 4 with 409 (`origin_seq_gap`) of 2332; with one lane 18 and 1.

## The longest single statement, and how much the runs differ

Since #4919 the script also tells the longest single statement of a request with its shape (`Longest statement`) and, apart from it, the longest wait of a pipeline (`Longest pipeline wait`); before, it had only the sum per request.
The hub counts a wait of a connection while a pipeline is on as one statement (`agent_hub.http.timing.PIPELINE_SHAPE`), though it may cover several, and a report runs its statements in pipelines.
Of a statement sent in a pipeline only the send is timed under its own shape; the server's time of it is in the wait of the pipeline.
So `Longest statement` is the longest among the statements timed singly, and for a report the two values belong together.
Six later runs of the script, each in another 8-core test VM, were much slower than the run above: at phase 1 the hub used 99 % to 124 % of a core against 45 %, and the median of all requests was 32.9 ms to 343.2 ms against 7.6 ms.
The unchanged develop 1952a17 was as slow in such a VM: it used 124 % of a core at phase 1 (run tr-a35b4c056109).
The script with and without the new values used about as much of a core in one such VM (run tr-b72fb56a3aa9: 124 % and 116 % with the first of them, 120 % without).
So neither a change of the hub's code nor the new values of the script explain the difference, which points to the surroundings of a run.
The runs do not prove that the VM or its host is the cause: nothing of either was measured, and no run repeated the first one's speed.

Run tr-cc4289e4b7d3 at dabfed4, all requests and the three calls with the longest values:

| Phase | Call | Variant | Over 100 ms | Median | p99 | Slowest | Longest thread | Longest connection | Longest db | Longest statement | Longest pipeline wait |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | all | lanes | 704 of 4108 | 32.9 | 277.5 | 392.6 | 17.6 | 65.6 | 290.1 | 64.3 | 101.0 |
| 1 | all | one-lane | 2657 of 4108 | 136.0 | 531.0 | 778.4 | 210.4 | 95.3 | 376.6 | 144.7 | 145.5 |
| 1 | outbox | lanes | 471 of 1176 | 71.1 | 313.1 | 392.6 | 13.6 | 41.0 | 290.1 | 64.3 | 101.0 |
| 1 | outbox | one-lane | 998 of 1176 | 312.8 | 599.2 | 778.4 | 210.4 | 77.1 | 244.8 | 25.7 | 145.5 |
| 1 | work-start | lanes | 50 of 368 | 38.7 | 196.1 | 218.9 | 11.5 | 36.1 | 122.4 | 24.6 | 0.0 |
| 1 | work-start | one-lane | 262 of 368 | 148.4 | 357.4 | 376.1 | 170.7 | 95.3 | 158.8 | 30.8 | 0.0 |
| 1 | github-budgets | lanes | 27 of 83 | 49.1 | 246.0 | 246.0 | 11.0 | 22.6 | 192.0 | 58.9 | 0.0 |
| 1 | github-budgets | one-lane | 71 of 83 | 257.8 | 589.5 | 589.5 | 147.8 | 45.1 | 376.6 | 144.7 | 0.0 |
| 2 | all | lanes | 7974 of 8212 | 376.1 | 1244.1 | 1887.8 | 1221.3 | 412.1 | 379.1 | 335.5 | 179.8 |
| 2 | all | one-lane | 7986 of 8212 | 286.0 | 886.1 | 1132.5 | 623.6 | 149.4 | 434.1 | 347.4 | 226.3 |
| 2 | outbox | lanes | 2292 of 2332 | 385.8 | 785.0 | 1062.8 | 25.1 | 393.3 | 257.6 | 126.9 | 179.8 |
| 2 | outbox | one-lane | 2286 of 2332 | 334.9 | 967.0 | 1132.5 | 623.6 | 85.5 | 337.2 | 101.8 | 226.3 |
| 2 | work-start | lanes | 715 of 718 | 351.8 | 601.8 | 701.8 | 120.0 | 393.5 | 137.4 | 128.6 | 0.0 |
| 2 | work-start | one-lane | 715 of 718 | 425.3 | 709.6 | 749.9 | 522.7 | 85.8 | 131.9 | 89.4 | 0.0 |
| 2 | github-budgets | lanes | 172 of 172 | 1035.7 | 1848.4 | 1887.8 | 1145.1 | 350.5 | 379.1 | 335.5 | 0.0 |
| 2 | github-budgets | one-lane | 172 of 172 | 578.3 | 942.7 | 948.9 | 507.7 | 126.3 | 434.1 | 347.4 | 0.0 |

- The hub used 99 % of a core at phase 1 with the lanes and 119 % with one lane, 122 % and 126 % at phase 2.
  The run with the lanes came first in the VM, so the difference at phase 1 may be the VM's as well as the variant's.
- Among the statements of a report that are timed singly the longest was its `COMMIT` in every phase and variant: 64.3 ms and 25.7 ms at phase 1, 126.9 ms and 101.8 ms at phase 2.
  The longest wait of a pipeline of a report was 101.0 ms and 145.5 ms at phase 1, 179.8 ms and 226.3 ms at phase 2.
  Besides the reports only the state call had waits of a pipeline (up to 60.3 ms).
- The longest single statement of a work start was a `COMMIT` of up to 128.6 ms, or at phase 1 with one lane the read of its task (`SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task`, 30.8 ms).
- The longest single statement of all was the write of the GitHub budgets (`INSERT INTO hub.github_budget_word`): 144.7 ms at phase 1 with one lane, 335.5 ms and 347.4 ms at phase 2.
  With the lanes at phase 1 the longest of all was the `COMMIT` of a report (64.3 ms).
- The statement that takes the lock of a chunk's write (`pg_advisory_xact_lock`) took up to 206.8 ms at phase 2 with the lanes.
  That is the time the hub's process saw pass for the statement; how much of it was a wait for the lock the run does not tell.
- The time of a statement is taken in the hub's process, so where the process has no room it holds the wait of its thread for the interpreter besides the time in the database.
  A value over 100 ms is therefore above the comparison value of this script and no proof that the statement itself was over its maximum.
  No run in a VM as fast as the first one has these values yet.
- Every report was accepted in this run, in both variants and both phases.

## What this does and does not show

- At the rate of production, on a machine where the process has room, the lanes change nothing that this measurement can tell apart: the longest wait is 8.6 ms for a thread and 3.7 ms for a connection in either variant.
- Where the process has no room, at twice that rate or in a slower run, the lanes keep reports and work starts from waiting behind other device requests for a thread (longest 25.1 ms against 623.6 ms for a report at phase 2 of the last run).
- At phase 2, and only there, the longest wait for a connection was higher with the lanes in both runs kept in full (184.2 ms against 65.5 ms, 412.1 ms against 149.4 ms); the first run also has the mean (61.2 ms against 15.2 ms).
  At phase 1 of the last run it is the other way: the longest wait for a connection was lower with the lanes, for a report 41.0 ms against 77.1 ms and for a work start 36.1 ms against 95.3 ms.
  The table of the last run has longest values only, no means, so it shows no price of the lanes at phase 1.
- In the last run the other calls also waited longer for a thread with the lanes at phase 2 (all requests up to 1221.3 ms against 623.6 ms, the GitHub budgets up to 1145.1 ms against 507.7 ms).
- At phase 2 both runs kept in full have the higher median of all requests with the lanes (133.6 ms against 107.9 ms, 376.1 ms against 286.0 ms), while the p99 and the slowest request point the other way in the first run (327.3 ms against 342.9 ms, 498.6 ms against 523.7 ms) and the same way as the median in the last (1244.1 ms against 886.1 ms, 1887.8 ms against 1132.5 ms).
  At phase 1 of the last run the median is lower with the lanes (32.9 ms against 136.0 ms), where the order of the two in the VM may be the reason.
- A first run of the same two commands on the same day (run tr-efacdbc33614) gave other figures for `one-lane` at phase 2: median 272.2 ms, p99 928.2 ms, slowest 1373.3 ms, longest wait for a thread 723.6 ms, 309 reports refused with 409 and 11 with 429 of 2332, while the hub with the lanes accepted all 2332.
  Only the end of that run's output was kept, so its other figures are not here.
- The figures spread widely from run to run and from VM to VM, so they compare two variants only within one run, and these runs do not decide which variant answers faster under overload.
- Nothing here measures production: the scene has one hub process, a database on the same machine and no other work of the process.
