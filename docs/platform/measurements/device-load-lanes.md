# The mixed device load with and without the worker lanes

Measured 2026-12-31 at develop 1952a17 with `docs/platform/measurements/device-load/run.sh` in an 8-core test VM with a PostgreSQL of its own (run tr-afd050352cc7).
The script sends one hub process the device requests of production per minute (phase `1`) and twice as many (phase `2`).
`lanes` is the hub as it is: reports (`POST /v1/device/outbox`) and work starts (`POST /v1/device/work-start`) have worker lanes of their own (#4744, #4805).
`one-lane` is the same hub with `--one-lane`: their work shares the device lane.

    bash docs/platform/measurements/device-load/run.sh --title lanes --phases 1 2
    bash docs/platform/measurements/device-load/run.sh --title one-lane --one-lane --phases 1 2

All times are in ms.
`thread` and `connection` are the mean wait for a worker thread and for a database connection; `Longest` is the longest single wait of whichever request had it.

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

- The hub used 45 % of a core with the lanes and 46 % with one lane.
- No request waited longer than 8.6 ms for a thread or 3.7 ms for a connection in either variant.
- The requests over 100 ms are reports, and their time is in their statements: the longest sum of the statements of one report was 127.1 ms and 131.2 ms.
  These are single values over the bound of 100 ms, in both variants.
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

- The hub's process used 123 % of a core with the lanes and 127 % with one lane: at this rate the one process is full, and most requests are over 100 ms in both variants.
- With the lanes a report or a work start hardly waits for a thread (mean 1.9 ms and 1.6 ms, longest 12.1 ms and 30.4 ms); with one lane it waits a mean of 30.5 ms and 35.4 ms and up to 216.1 ms and 170.6 ms.
- With the lanes the wait moves to the database connection: a mean of 61.2 ms per request and up to 184.2 ms, against 15.2 ms and 65.5 ms with one lane.
  More threads work at once on the same pool of ten connections.
- The pulls were slower with the lanes in this run (median 108.9 ms against 80.3 ms, 1843 against 774 over 100 ms).
- Reports refused: with the lanes 23 with 429 and 4 with 409 (`origin_seq_gap`) of 2332; with one lane 18 and 1.

## What this does and does not show

- At the rate of production the lanes change nothing that this measurement can tell apart: no request waits for a thread or a connection in either variant.
- At twice that rate the lanes keep reports and work starts from waiting behind other device requests for a thread, and pay for it with waits for a connection; the answers as a whole were not faster in this run.
- A first run of the same two commands on the same day (run tr-efacdbc33614) gave other figures for `one-lane` at phase 2: median 272.2 ms, p99 928.2 ms, slowest 1373.3 ms, longest wait for a thread 723.6 ms, 309 reports refused with 409 and 11 with 429 of 2332, while the hub with the lanes accepted all 2332.
  Only the end of that run's output was kept, so its other figures are not here.
  Phase 2 therefore spreads widely from run to run, and two runs do not decide which variant answers faster under overload.
- Nothing here measures production: the scene has one hub process, a database on the same machine and no other work of the process.
