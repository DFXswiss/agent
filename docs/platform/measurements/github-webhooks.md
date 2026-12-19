# `POST /v1/github/webhooks` at production volume: the ADR-1191 measurement (2026-12-19)

Follow-up of #1280, which the owner merged on 2026-12-15 without the route-level measurement of [ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) section 2.

Result: no single request of 4,320 at a volume like production's took longer than 100 ms; the slowest took 93.3 ms (a burst of four 1 MiB deliveries on one core).
The route holds the bound at `develop` `6be68415`, so this records the figures and changes no code (ADR-1191 section 6 asks for a fix only above the bound).

## Setup

- A work VM of the platform with 1 CPU and 2 GiB (Ubuntu 24.04, Python 3.12.3, PostgreSQL 16.16 in the same VM); one core is the strictest size the platform gives.
- The hub at `develop` `6be68415`, unchanged, started as production starts it: `agent_hub.cli.HubServer` on uvicorn 0.58.0, one process, its own pool, its jobs running.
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
| `hub.audit` | 10,000,000 (the chain the write audit appends to) |
| `hub.core_repo`, `hub.core_pull`, `hub.core_pull_change` | 50, 50,000 and 500,000 (the seed of `tests/platform/hub/pulls/test_pulls_read_timing.py`) |
| `hub.device` | 5 active platform devices (each stored delivery hints them) |
| `hub.platform_key` | one certified epoch, so every delivery is sealed |

- The hook that signs every delivery is the oldest active one, the last of `store.active_secrets`: all 20 HMACs run before it matches.
- Every delivery names the listed core repository `dfxswiss/repo-25` (1,000 open pull requests into `develop`), so the hand-off to the pull reader (`agent_hub.pulls.handoff`) reads and writes the core pull tables in the delivery's transaction.
  A `push` to `develop` reads all 1,000 open pull requests into it; a `check_run` of the head of pull request 500 writes the check and computes that pull request's CI again.
- The read timing seed gives all 1,000 pull requests of a repository one head SHA; `measure.py` gives each pull request a head of its own (`HEADS`), as in production, where a head belongs to one pull request.

The cases, 100 requests each unless named: `push`, `pull_request`, `check_run` and `issue_comment` with bodies of 4 KiB, 32 KiB, 256 KiB and exactly `MAX_BODY` (1 MiB), one after the other with 40 ms between starts; a refused signature (4 KiB, 1 MiB), a replay of a stored 1 MiB delivery, 20 bodies of 1 MiB + 1 B and 20 of 4 MiB; then bursts as GitHub sends them after a CI run: 10 rounds of 16 `check_run` deliveries of 4 KiB at once and 10 rounds of 4 of 1 MiB at once.

## Results

Two runs on the same database, 2,160 requests each; every request answered as expected (200, 401, 409 or 413).
Max is the bound of ADR-1191; median and p99 are reporting aids.

| Case | Run 1 max ms | Run 1 median ms | Run 2 max ms | Run 2 median ms | > 100 ms |
|---|---|---|---|---|---|
| push 4 KiB | 43.47 | 14.99 | 43.65 | 13.42 | 0 |
| pull_request 4 KiB | 16.98 | 4.41 | 15.99 | 5.21 | 0 |
| check_run 4 KiB | 21.05 | 5.67 | 20.00 | 7.82 | 0 |
| issue_comment 4 KiB | 25.23 | 5.44 | 26.37 | 4.91 | 0 |
| push 32 KiB | 58.91 | 13.05 | 53.42 | 10.96 | 0 |
| pull_request 32 KiB | 33.79 | 7.76 | 33.42 | 6.45 | 0 |
| check_run 32 KiB | 15.75 | 6.59 | 19.88 | 7.31 | 0 |
| issue_comment 32 KiB | 17.08 | 5.94 | 19.35 | 5.15 | 0 |
| push 256 KiB | 39.57 | 12.24 | 42.76 | 12.24 | 0 |
| pull_request 256 KiB | 48.02 | 6.53 | 35.13 | 8.06 | 0 |
| check_run 256 KiB | 13.40 | 6.71 | 9.46 | 6.29 | 0 |
| issue_comment 256 KiB | 15.51 | 6.69 | 15.62 | 8.27 | 0 |
| push 1 MiB | 73.20 | 29.67 | 64.26 | 20.91 | 0 |
| pull_request 1 MiB | 39.82 | 12.71 | 40.07 | 12.88 | 0 |
| check_run 1 MiB | 49.78 | 13.72 | 44.56 | 13.56 | 0 |
| issue_comment 1 MiB | 45.24 | 13.08 | 53.04 | 13.55 | 0 |
| refused signature 4 KiB (401) | 11.56 | 3.18 | 8.65 | 3.24 | 0 |
| refused signature 1 MiB (401) | 22.80 | 10.12 | 20.20 | 9.87 | 0 |
| refused replay 1 MiB (409) | 28.88 | 12.17 | 19.75 | 12.84 | 0 |
| refused size 1 MiB + 1 B (413, 20) | 0.56 | 0.48 | 0.66 | 0.42 | 0 |
| refused size 4 MiB (413, 20) | 1.06 | 0.56 | 0.63 | 0.48 | 0 |
| burst 16 × check_run 4 KiB (160) | 80.42 | 39.72 | 79.95 | 46.96 | 0 |
| burst 4 × check_run 1 MiB (40) | 75.78 | 53.17 | 93.27 | 51.17 | 0 |
| all 2,160 | 80.42 | | 93.27 | | 0 |

The longest time between uvicorn's hand-over and the start of the application was 33.7 ms (run 1) and 19.9 ms (run 2), both in a burst: the request waited for the event loop, and the measure counts it.

## What bears on the margin

- The bursts are closest to the bound: their requests wait for each other.
  Every stored delivery takes the advisory lock `hub.github_delivery` (`store.LOCK`, ADR-1191 section 9) and holds it until its transaction commits, and the hand-off to the pull reader runs in that transaction, so the hand-offs of deliveries that arrive together run one after the other.
- A first run with the unchanged read timing seed, where one `check_run` computes the CI of all 1,000 pull requests that share its head, went over the bound: 77 of 160 requests of the 4 KiB burst (at most 180.0 ms), 7 of 40 of the 1 MiB burst (at most 133.1 ms) and two single requests (117.0 ms and 362.4 ms).
  `pg_stat_statements` over a burst of that run: `SELECT pg_advisory_xact_lock(hashtext($1))` 160 calls, mean 30.5 ms, at most 70.4 ms - nearly all of the time; the profile of the hub (`py-spy`) put most of the lock's holding into `handoff.recompute_head` reading the 1,000 pull requests.
  A head shared by that many pull requests does not occur in production, so this is no violation; it shows that the delivery lock makes the time of one hand-off the waiting time of every delivery behind it.
  Should a route measurement go over the bound, the first repair is to store the delivery alone under the lock and hand it off in a transaction of its own after the commit (`handoff.hand_off_safely` already keeps the delivery when the hand-off fails).
- The job `supervision.sweep` logged one statement of 137 ms and 144 ms right after each start of the hub (`hub.statement owner="job supervision.sweep"`); it runs outside a request, no measured request waited for it, and it is outside this measurement.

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

`prepare` takes about six minutes on one core (the audit rows take five).
