# `POST /v1/github/webhooks` at production volume: the ADR-1191 measurement (2026-12-19)

Follow-up of #1280, which the owner merged on 2026-12-15 without the route-level measurement of [ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) section 2.

Result: no single request of the two final runs (4,320 requests at a volume like production's) took longer than 100 ms; the slowest took 96.7 ms (a burst of sixteen 4 KiB deliveries on one core), every request sent one at a time at most 49.3 ms (a warm-up delivery right after the start).
A first run with a harsher seed went over 100 ms in its bursts ([What bears on the margin](#what-bears-on-the-margin)), so the call is the violation [V50](../hub-call-inventory.md#v50) of the inventory until a run of CI measures it within the bound (owner order of 2026-12-19); its repair, the delivery alone under the lock, is a pull request of its own.
This pull request records the figures and changes no code.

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
  A head shared by that many pull requests is rare in production, but these are requests of the call over 100 ms on a work VM, so the call is the violation [V50](../hub-call-inventory.md#v50) (owner order of 2026-12-19); the run shows that the delivery lock makes the time of one hand-off the waiting time of every delivery behind it.
  The repair is to store the delivery alone under the lock and hand it off in a transaction of its own after the commit (`handoff.hand_off_safely` already keeps the delivery when the hand-off fails), in a pull request of its own with the figures before and after (ADR-1191 section 6).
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
`prepare` takes about seven minutes on one core (the audit rows take five and a half) and leaves about 7 GB of database.
