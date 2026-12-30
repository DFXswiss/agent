# `POST /v1/github/webhooks` at production volume: the ADR-1191 measurement (2026-12-19)

Follow-up of #1280, which the owner merged on 2026-12-15 without the route-level measurement of [ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) section 2.

Result: no single request of the two final runs (4,320 requests at a volume like production's) took longer than 100 ms; the slowest took 96.7 ms (a burst of sixteen 4 KiB deliveries on one core), every request sent one at a time at most 49.3 ms (a warm-up delivery right after the start).
A first run with a harsher seed went over 100 ms in its bursts ([What bears on the margin](#what-bears-on-the-margin)), so the call is the violation [V50](../hub-call-inventory/M-PR4525.md) of the inventory until a run of CI measures it within the bound (owner order of 2026-12-19).
#1844 recorded the figures without a change of code; the repair is #1866 with its figures before and after ([Repair of V50](#repair-of-v50-1866)).

## Setup

- A work VM of the platform with 1 CPU and 2 GiB (Ubuntu 24.04, Python 3.12.3, PostgreSQL 16.16 in the same VM); one core is the strictest size the platform gives.
- The hub at `develop` `6be68415`, unchanged, started exactly as `agent-hub serve` starts it: `agent_hub.cli.build_server` (`timing.configure`, the app with the frozen start heap, uvicorn 0.58.0 with the production settings, `HubServer`) and the server observers of `cli.serve`; one process, its own pool, its jobs running.
  The only addition is the measuring wrapper around the app (below).
- `setup.sh` and `measure.py` in [github-webhooks/](github-webhooks/) prepare the VM, fill the database, start the hub, send the deliveries and print the tables below.
- The measure is the one of ADR-1191 section 2, taken in the hub's process for every single request.
  It starts when uvicorn hands the request line and headers to the application (when it builds the request's `RequestResponseCycle`, before the task that runs the app is scheduled).
  It ends when the `send` of the last `http.response.body` returned, or when the hub stops working on the request.
  Receiving the body, the pipeline, the write audit, every statement and every wait are inside it.
- A delivery is what the GitHub double sends (`agent_doubles.github.webhooks`), signed with the pasted hex text of the hook's secret as GitHub signs (#1280), grown to the named size with commit objects as a large push carries them.

The database, filled before the hub starts:

| Table | Rows |
|---|---|
| `hub.github_hook` | 400: 20 active (`store.MAX_ACTIVE`), 380 retired |
| `hub.github_delivery` | 2,000,000 (sealed routed fields of 300 B) |
| `hub.github_delivery_count` | 3,650 (a year of counters) |
| `hub.audit` | 10,000,000 (the chain the write audit appends to; see below) |
| `hub.core_repo`, `hub.core_pull`, `hub.core_pull_change` | 50, 50,000 and 500,000 (the seed of `tests/platform/hub/pulls/test_pulls_read_timing.py`) |
| `hub.device` | 5 active platform devices (each stored delivery hints them) |
| `hub.platform_key` | one certified epoch, so every delivery is sealed |

- `hub.audit` holds fewer rows than production's about 11.8 million (ADR-1191, 2026-12-14), because the disk of a work VM holds no more: a seed of 15 million filled it.
  The count does not bear on the time: an append reads only the newest row by the primary key (`agent_hub.audit.chain.append_audits`) and inserts one row.
  `pageinspect` on the seeded `hub.audit_pkey`: level 2 (root, one inner level, 27,323 leaf pages of 366 rows), which holds about 49 million rows at that height, so production's count walks the same three pages.
- The hook that signs every delivery is the oldest active one, the last of `store.active_secrets`: all 20 HMACs run before it matches.
- Every delivery names the listed core repository `dfxswiss/repo-25` (1,000 open pull requests: 857 into `develop`, 143 release pull requests from `develop` into `staging`), so the hand-off to the pull reader (`agent_hub.pulls.handoff`) reads and writes the core pull tables in the delivery's transaction.
  A `push` to `develop` reads the 857 open pull requests into it and the numbers of the 143 with `develop` as head; a `check_run` of the head of pull request 500 writes the check and computes that pull request's CI again.
- The read timing seed gives all 1,000 pull requests of a repository one head SHA; `measure.py` gives each pull request a head of its own (`HEADS`), as in production, where a head belongs to one pull request.

The cases, 100 requests each unless named:

- First 20 `push` deliveries of 4 KiB right after the start (`warm`, measured and counted like every other).
- Then `push`, `pull_request`, `check_run` and `issue_comment` with bodies of 4 KiB, 32 KiB, 256 KiB and exactly `MAX_BODY` (1 MiB), one after the other with a pause of 40 ms after each answer.
- A refused signature (4 KiB, 1 MiB), a replay of a stored 1 MiB delivery, 20 bodies of 1 MiB + 1 B and 20 of 4 MiB.
- Then bursts as GitHub sends them after a CI run: 10 rounds of 16 `check_run` deliveries of 4 KiB at once and 10 rounds of 4 of 1 MiB at once.

## Results

Two runs on the same database, 2,160 requests each (20 + 1,600 + 300 + 40 + 200); every request answered as expected (200, 401, 409 or 413).
Max is the bound of ADR-1191; the median is a reporting aid.

| Case | Run 1 max ms | Run 1 median ms | Run 2 max ms | Run 2 median ms | > 100 ms |
|---|---|---|---|---|---|
| warm: push 4 KiB after the start (20) | 49.32 | 21.92 | 35.91 | 20.67 | 0 |
| push 4 KiB | 32.91 | 21.70 | 22.89 | 13.52 | 0 |
| pull_request 4 KiB | 13.38 | 8.09 | 15.26 | 4.40 | 0 |
| check_run 4 KiB | 25.91 | 7.46 | 18.25 | 5.97 | 0 |
| issue_comment 4 KiB | 16.40 | 8.91 | 21.20 | 5.75 | 0 |
| push 32 KiB | 18.41 | 12.54 | 16.95 | 10.40 | 0 |
| pull_request 32 KiB | 26.40 | 7.18 | 30.07 | 4.60 | 0 |
| check_run 32 KiB | 14.33 | 4.47 | 20.06 | 5.35 | 0 |
| issue_comment 32 KiB | 15.76 | 7.69 | 17.04 | 5.97 | 0 |
| push 256 KiB | 26.51 | 12.98 | 25.72 | 13.08 | 0 |
| pull_request 256 KiB | 18.76 | 8.26 | 16.95 | 9.12 | 0 |
| check_run 256 KiB | 15.24 | 9.17 | 18.85 | 10.03 | 0 |
| issue_comment 256 KiB | 17.00 | 8.42 | 16.17 | 7.70 | 0 |
| push 1 MiB | 35.29 | 20.35 | 41.54 | 18.79 | 0 |
| pull_request 1 MiB | 30.22 | 16.87 | 19.09 | 12.59 | 0 |
| check_run 1 MiB | 15.21 | 12.68 | 22.35 | 12.84 | 0 |
| issue_comment 1 MiB | 37.03 | 12.31 | 25.91 | 12.37 | 0 |
| refused signature 4 KiB (401) | 10.35 | 2.45 | 13.40 | 3.09 | 0 |
| refused signature 1 MiB (401) | 13.27 | 10.99 | 20.73 | 10.29 | 0 |
| refused replay 1 MiB (409) | 24.75 | 15.82 | 21.96 | 14.36 | 0 |
| refused size 1 MiB + 1 B (413, 20) | 0.69 | 0.44 | 0.66 | 0.44 | 0 |
| refused size 4 MiB (413, 20) | 0.84 | 0.44 | 1.14 | 0.50 | 0 |
| burst 16 × check_run 4 KiB (160) | 96.66 | 55.25 | 81.25 | 46.53 | 0 |
| burst 4 × check_run 1 MiB (40) | 68.68 | 48.24 | 79.39 | 49.15 | 0 |
| all 2,160 | 96.66 | | 81.25 | | 0 |

The longest time between uvicorn's hand-over and the start of the application was 22.9 ms (run 1) and 21.6 ms (run 2), both in a burst: the request waited for the event loop, and the measure counts it.

## What bears on the margin

- The bursts are closest to the bound, 3.3 ms below it at worst: their requests wait for each other.
  Every stored delivery takes the advisory lock `hub.github_delivery` (`store.LOCK`, ADR-1191 section 9) and holds it until its transaction commits, and the hand-off to the pull reader runs in that transaction, so the hand-offs of deliveries that arrive together run one after the other.
- A first run with the unchanged read timing seed (and the app built by `create_app` without the frozen start heap), where one `check_run` computes the CI of all 1,000 pull requests that share its head, went over the bound: 77 of 160 requests of the 4 KiB burst (at most 180.0 ms), 7 of 40 of the 1 MiB burst (at most 133.1 ms) and two single requests (117.0 ms and 362.4 ms).
  `pg_stat_statements` over a burst of that run: `SELECT pg_advisory_xact_lock(hashtext($1))` 160 calls, mean 30.5 ms, at most 70.4 ms - nearly all of the time; the profile of the hub (`py-spy`) put most of the lock's holding into `handoff.recompute_head` reading the 1,000 pull requests.
  A head shared by that many pull requests is rare in production, but these are requests of the call over 100 ms on a work VM, so the call is the violation [V50](../hub-call-inventory/M-PR4525.md) (owner order of 2026-12-19); the run shows that the delivery lock makes the time of one hand-off the waiting time of every delivery behind it.
  The repair, in a pull request of its own with the figures before and after (ADR-1191 section 6), shortens the work under the lock: [Repair of V50](#repair-of-v50-1866).
- The job `supervision.sweep` logged one statement of 163.8 ms and 133.5 ms right after each start of the hub (`hub.statement owner="job supervision.sweep"`).
  It runs outside a request and no measured request waited for it, but by ADR-1191 section 3 a statement over 100 ms is a violation of its own; it is outside this measurement and needs its own follow-up.

## Repair of V50 (#1866)

The delivery lock itself stays: it orders the feed by `seq`.
What changes is the work under it: `handoff.recompute_head` used to read and lock every pull request of a check's head and skip in Python those whose rollup did not change; it now reads and locks only the rows whose `ci` or `ci_counts` differ, the filter the same function already used for the listed branches.
The checks of one CI run mostly leave the rollup as it is, so their hand-offs now read no pull request at all and hold the lock for a few statements.

A first try moved the hand-off into a transaction of its own after the commit of the delivery, which made it worse in the case that went over (120 instead of 74 of the 160 requests of the 4 KiB burst over 100 ms): the hand-offs then waited for each other on the row locks of the same 1,000 pull requests and shared the one core.
It is not part of the repair.

Before and after on the same database and work VM, the hub started as `agent-hub serve`, 2,160 requests per run (`measure.py heads --shared` puts all pull requests of a repository on one head as the read timing seed has them, `heads` without it gives each its own):

| Run | Heads | > 100 ms | Slowest ms | Burst 16 × 4 KiB max / median ms | Burst 4 × 1 MiB max / median ms |
|---|---|---|---|---|---|
| develop `6be68415` | shared | 78 (74 + 3 in the bursts, one `check_run` 4 KiB of 291.2 ms) | 291.15 | 151.50 / 96.95 | 108.42 / 66.28 |
| #1866 | shared | 0 | 97.38 | 97.38 / 63.59 | 95.26 / 52.17 |
| #1866 | own | 0 | 89.99 | 77.04 / 49.90 | 89.99 / 50.89 |

Every request sent one at a time after the repair took at most 67.2 ms (shared heads, a 1 MiB push) and 42.4 ms (own heads).
The bursts stay the closest to the bound on one core: sixteen hand-offs share it, each with its parse, statements and answer.

## W1 of ADR-1937: what a body's size costs (2026-12-21)

The open points of [ADR-1937](../adr/1937-the-hub-takes-every-github-webhook-event-and-stores-every-delivery.md) section 7, measured by #1964 with [github-webhooks/w1.py](github-webhooks/w1.py) on a work VM with 1 CPU and 2 GiB (Ubuntu 24.04, Python 3.12.3, PostgreSQL 16.16 in the same VM, uvicorn 0.58.0).
Each cell is median / largest in ms of 9 runs (the stored ones of 5), bodies of compact JSON shaped like a large push (commits with ids, messages of varied words and file lists).

### Size of the payloads

GitHub's example payloads (`api.github.com/index.json` of the npm package `@octokit/webhooks-examples` 7.6.1, the examples of GitHub's documentation): 329 examples of 58 events, compacted as GitHub sends them, smallest 915 B, median 7,741 B, largest 26,935 B (`pull_request`).
The largest events: `pull_request` (median 23,741 B), `pull_request_review_comment`, `pull_request_review_thread`, `pull_request_review`, `deployment_review` (22 to 26 KB), `workflow_run` (19 KB), `issues` (12 KB).
An example payload is far below the bound of 1 MiB; a larger body comes from what GitHub puts into it in production (a push of many commits, long texts), whose sizes the stored `size` of `hub.github_delivery_raw` records from W1's release on (the bytes per day are W4).

### The route's work per size

| Size | HMAC, 20 keys | JSON parse | SHA-256 | Insert, pglz (W1) | Insert, lz4 | Insert, uncompressed | Receive (loopback) |
|---|---|---|---|---|---|---|---|
| 4 KiB | 0.04 / 0.05 | 0.00 / 0.01 | 0.00 / 0.00 | 0.20 / 0.98 | 0.16 / 1.06 | 0.24 / 0.98 | 0.02 / 0.07 |
| 64 KiB | 0.42 / 0.50 | 0.06 / 0.08 | 0.02 / 0.02 | 0.89 / 1.72 | 0.32 / 1.06 | 0.30 / 0.89 | 0.03 / 0.08 |
| 256 KiB | 1.65 / 3.34 | 0.28 / 1.56 | 0.08 / 0.09 | 3.45 / 4.39 | 0.84 / 2.02 | 0.81 / 1.64 | 0.08 / 0.16 |
| 1 MiB | 6.51 / 6.69 | 1.20 / 1.41 | 0.33 / 0.37 | 13.14 / 14.64 | 3.18 / 4.59 | 2.41 / 3.83 | 0.28 / 0.42 |
| 2 MiB | 12.90 / 12.97 | 2.38 / 3.00 | 0.64 / 0.67 | 25.05 / 27.77 | 5.92 / 8.08 | 4.41 / 5.84 | 0.45 / 0.47 |
| 4 MiB | 25.87 / 26.30 | 5.07 / 6.14 | 1.31 / 1.36 | 50.03 / 54.09 | 11.35 / 14.49 | 8.72 / 11.38 | 0.83 / 1.18 |
| 8 MiB | 51.54 / 51.62 | 11.38 / 12.28 | 2.58 / 3.25 | 100.65 / 111.99 | 22.98 / 36.28 | 18.72 / 23.07 | 1.68 / 2.32 |
| 16 MiB | 103.32 / 110.90 | 26.66 / 28.87 | 5.19 / 5.27 | 199.12 / 212.89 | 48.99 / 53.92 | 43.13 / 49.60 | 3.52 / 3.80 |
| 25 MB | 152.91 / 153.91 | 38.40 / 43.22 | 7.61 / 7.71 | 304.97 / 328.53 | 76.04 / 81.93 | 76.15 / 83.04 | 4.97 / 12.04 |

- HMAC: `deliveries.signature_valid` against the `store.MAX_ACTIVE` (20) secrets the route compares, constant-time, the matching one last; with one key it is a twentieth (0.32 ms per MiB).
- Insert: the one statement `store.STORE_RAW` with its lock (`store_raw`); the commit after it took at most 8.2 ms at 25 MB.
  pglz is PostgreSQL's default for `bytea` and what W1's migration keeps; lz4 (`ALTER COLUMN body SET COMPRESSION lz4`) and `STORAGE EXTERNAL` (no compression) were measured beside it.
  The 289 MB of bodies stored per variant took 169 MB with pglz, 116 MB with lz4 and 300 MB uncompressed (these bodies of random words compress worse than GitHub's JSON).
- Receive: from uvicorn's hand-over of the request to the application holding the whole body, with the hub's uvicorn settings, over a local TCP socket.
  That is the lower bound: GitHub's request crosses the internet, and ADR-1191's measure counts the receipt of the body, so a body arrives no faster than the bandwidth between GitHub and the hub carries it (at 1 Gbit/s 8.4 ms per MiB, 25 MB in 200 ms; the hub's bandwidth to GitHub is not measured here).

### The route after W1, at volume

`measure.py run --runs 20` on the same VM: the hub started as `agent-hub serve` starts it, its jobs running, so the relay `webhooks.relay` hands every delivery on beside the requests.
The database was prepared with `--deliveries 200000 --audit 200000` (the disk of the VM holds no more; neither table is read by the route any more, and the audit's index has the same height, level 2), the rest as in [Setup](#setup), own heads.
The cases are those of [Setup](#setup) with 20 requests each and `workflow_job`, an event no reader of today routes, added.

| Case | n | Max ms | Median ms | > 100 ms |
|---|---|---|---|---|
| warm: push 4 KiB after the start | 20 | 14.06 | 7.70 | 0 |
| push, pull_request, check_run, issue_comment, workflow_job 4 KiB | 100 | 20.07 | 6.62 | 0 |
| the same 32 KiB | 100 | 13.86 | 5.91 | 0 |
| the same 256 KiB | 100 | 10.53 | 5.44 | 0 |
| the same 1 MiB | 100 | 32.16 | 13.71 | 0 |
| refused signature 4 KiB (401) | 20 | 6.90 | 2.24 | 0 |
| refused signature 1 MiB (401) | 20 | 12.37 | 9.48 | 0 |
| refused replay 1 MiB (409) | 20 | 17.64 | 12.14 | 0 |
| refused size 1 MiB + 1 B and 4 MiB (413) | 8 | 0.66 | 0.59 | 0 |
| burst 16 × check_run 4 KiB | 160 | 54.81 | 21.80 | 0 |
| burst 4 × check_run 1 MiB | 40 | 65.08 | 50.89 | 0 |
| all | 688 | 65.08 | | 0 |

- Every request answered as expected; the longest wait between uvicorn's hand-over and the start of the application was 4.5 ms.
- A stored delivery takes 10 statements in its request (the hub's request log), against 18 to 23 before W1: the hand-off left the request, and with it the lock that made the bursts wait for each other's hand-off ([What bears on the margin](#what-bears-on-the-margin)); the bursts' slowest fell from 96.7 and 79.4 ms (#1844) to 54.8 and 65.1 ms.
- After the run the relay's position was the newest stored delivery (620 of 620 handed on), no hand-off failed, the 80 `workflow_job` deliveries were stored and are in no feed row.
- No statement of the route or of the relay took 100 ms (the hub logs every such statement); the one statement over it in the run was the job `supervision.sweep`'s right after the start (101.5 ms), outside this change, as in #1844.
- The 177 MB of bodies took 14 MB with pglz: `measure.py` pads a body with repeated characters, which compresses far better than GitHub's payloads; the size the column takes per delivery in production is W4's.

### What follows for the bound of section 4.6

- At 1 MiB the route's own work is about 21 ms (6.5 HMAC, 1.2 parse, 0.3 digest, 13.1 insert, 0.3 receive on loopback), within the 58 ms to 76 ms the route took in production before W1 removed the hand-off from it.
- The HMACs alone pass 100 ms at 16 MiB, the pglz insert at 8 MiB; at GitHub's 25 MB the HMACs, the parse and the insert take about 500 ms with pglz and 270 ms with lz4, before the network.
  So no bound near 25 MB holds E-87 in one statement and one request on this hardware; the bound stays 1 MiB in W1 (`routes.MAX_BODY`).
- Raising it needs, beside these figures:
  - the HMAC against the one hook the delivery names (GitHub sends `X-GitHub-Hook-ID`) instead of all 20;
  - lz4 for the column where the production PostgreSQL is built with it (W1 cannot confirm that from the repository, so its migration keeps the default);
  - the body written in bounded parts above the size one insert takes within the bound;
  - the receipt time measured on the production hub's network.
  Each is a step of its own after W1; until then a delivery above 1 MiB is refused `413` and stays a known gap of E-94 (KONZEPT part D).

## Reproduce

In a work VM (`agent-resources` of the scripts: 1 CPU, 2 GiB), from a checkout of this repository:

```bash
bash docs/platform/measurements/github-webhooks/setup.sh "$PWD"
cd /root/agent
/root/venv/bin/python docs/platform/measurements/github-webhooks/measure.py prepare \
  --admin postgresql://postgres:bench@127.0.0.1:5432/postgres --state /root/bench
/root/venv/bin/python docs/platform/measurements/github-webhooks/measure.py run --state /root/bench --out /root/bench/run.jsonl
/root/venv/bin/python docs/platform/measurements/github-webhooks/measure.py report /root/bench/run.jsonl
```

`measure.py heads --admin <url> --state /root/bench [--shared]` switches the prepared database between the two kinds of heads.
`prepare` takes about seven minutes on one core (the audit rows take five and a half) and leaves about 7 GB of database; `--deliveries` and `--audit` seed fewer rows on a smaller disk.

The figures of W1 (the payloads' example sizes need the npm package, unpacked into a directory of its own and read as data only):

```bash
mkdir -p /root/untrusted/octokit && (cd /root/untrusted/octokit && npm pack @octokit/webhooks-examples && tar xzf ./*.tgz)
W1=docs/platform/measurements/github-webhooks/w1.py
/root/venv/bin/python -I $W1 sizes /root/untrusted/octokit/package/api.github.com/index.json
/root/venv/bin/python $W1 cpu
/root/venv/bin/python $W1 --runs 5 store --admin postgresql://postgres:bench@127.0.0.1:5432/postgres
/root/venv/bin/python $W1 receive
```
