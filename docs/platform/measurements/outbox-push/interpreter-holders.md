# What can hold the hub's interpreter: the candidates for the busy thread

[The measurement of `POST /v1/device/outbox`](../outbox-push.md) shows that a push goes over 100 ms when another thread of the hub computes.
This list names the code that can be that thread.

**It is derived from the code at 6720036b and from figures the repository already holds.**
**Which thread holds the interpreter in production is not measured.**
The one measurement that would name it is [at the end](#the-measurement-in-production-that-names-the-holder).

## How to read it

- The hub is one process with one interpreter lock: the event loop, every request thread, every job and every signal worker share it.
  No code under `src/agent_hub` starts a process pool or a subprocess.
- There are two ways to hold the lock:
  - **Ordinary Python code** hands it over when another thread asks, after the switch interval (5 ms today, the subject of #2708).
    Each round trip of a push can pay that once.
  - **One long call into C code** hands it over only when it returns, whatever the interval: `json.dumps` or `json.loads` of a large value, a sort, a collection of the garbage collector.
    #2708 does not shorten these.
- A thread that waits for PostgreSQL or for GitHub does not hold the lock.
- Figures marked **measured** stand in the repository, with their source; most include the time of the statements, so the Python part is smaller.
- Figures marked **estimate** are worked out from a measured one, and **guess** means read from the code without any figure.

## The strongest candidates

In the order in which I would look for them, a judgement from the code:

1. `audit.verify`: recomputes the hash chain row by row, for seconds at a time.
2. The ranking of devices and the decision of the model access: in `scheduler.reschedule`, `ciplace.place`, the `models.access_*` jobs and in requests.
3. `monitoring.metrics_frames`: by its design up to a quarter of a core.
4. Large answers: the state of a device, the fleet, the monitoring overview, the subscriptions' summary.
5. `reports.project` and `ghmirror.project` when many rows or deliveries arrive.

Several middling ones at the same time have the same effect as one long one; up to five jobs run at once (`jobs/runner.py`, `job_workers`).

## Jobs that compute in Python

Each runs in a thread of the serving process (`agent-hub-job`), none in the event loop and none in a process of its own.

| Job | Every | What it computes | Python time |
|---|---|---|---|
| `audit.verify` | 10 s | Canonical JSON and SHA-256 of every audit row, 500 rows a step, up to 5 s a pass with 50 ms between steps; the whole chain once in 24 h, else only new rows | **Measured**: slowest step 35.8 ms with its statements (`audit/verification.py`). **Estimate**: at most 2.1 s of a 5 s pass |
| `scheduler.reschedule` | 15 s | Ranks the devices for every waiting session and decides its model access | **Measured**: ranking 303 devices about 25 ms ([M71](../../hub-call-inventory/M71.md)); the access decision at 1,000 candidates 49 to 66 ms with its statements ([V7](../../hub-call-inventory/V7.md)). **Estimate**: up to about 90 ms per waiting session at that size |
| `ciplace.place` | 2 s | The same ranking for every waiting CI check | **Estimate**: about 25 ms per check at 303 devices |
| `models.access_review`, `models.access_pending` | 60 s, 30 s | The access decision for each session they look at | **Estimate**: as above, per session |
| `monitoring.metrics_frames` | 15 s | The frames of all fresh devices, sessions and VMs, 100 at a time, a pause of three times the slice after each | At most a quarter of a core by design. **Measured**: before the slices a run raised a request beside it from 54-65 to 118-180 ms (#2152) |
| `reports.project` | 5 s | The report rows of each new audit row, up to 5,000 read and 500 applied a step, up to 2 s a pass | **Measured**: 145 s for 2,000,000 rows (`reports/projection.py`). **Estimate**: about 36 ms per 500 rows |
| `ghmirror.project` | 1 s | Parses each stored GitHub delivery and builds its facts and digests, up to 500 a pass without a pause | **Guess**: under 1 ms a delivery, up to some 100 ms after a burst |
| `webhooks.relay` | 1 s | Reads, seals and hands on each new delivery | **Guess**: under 1 ms a delivery |
| `ghmirror.compare` | 30 s | Compares up to 2,000 mirrored rows with the reader's | **Guess**: some 10 ms a pass |
| `workflows.moves` | 1 s | Moves the tasks of a changed workflow, 200 a step, 10 ms between steps; nothing without a change | **Measured**: a step 69 to 77 ms in the median with its statements (`workflows/moves.py`) |
| `subscriptions.warm_signatures` | 1 h and after the start | One signature check for each stored subscription record not checked yet, 200 a transaction, no pause | **Measured**: 1,000 checks about 40 ms ([V7](../../hub-call-inventory/V7.md)). **Estimate**: up to 330 ms at its limit of 8,192, only after a start |
| `subscriptions.fill_steps` | 10 s | The steps of older samples, until they are all written | **Measured**: a step at most 9.15 ms with its statements |
| `tasks.counts` | 1 s | Counts tasks, almost all of it in PostgreSQL | **Measured**: a backfill step up to 65.6 ms with its statements ([M-PR2196](../../hub-call-inventory/M-PR2196.md)). **Guess**: a few ms of it Python |
| `prflow.shadow`, `evaluation.decide` | 60 s | Assess up to 200 and 100 open pull requests, each in its own transaction | **Guess**: a few ms each, up to some 100 ms a pass in small parts |
| `coordinator.sweep`, `openpulls.sweep` | 60 s | Decide up to 500 tasks and 500 pull requests, each in its own transaction | **Guess**: as above |
| `contexts.pr_outcomes_compare` | 5 min | Derives and compares the outcome of every covered link, 250 a page | **Guess**: some 10 ms a page |
| `pulls.read` | 1 s | GitHub's answers for the open pull requests, in an event loop of its own inside its thread | **Guess**: some ms per answer, more for a large one |
| `audit.event_batch` | 60 s | One audit row for the new events of each scope, up to 500 scopes | **Guess**: some 10 ms a pass |
| `capacity.rebalance` | 15 s | Looks for sessions to move away from short devices | **Guess**: some ms while no device is short |

## The other jobs

The other 81 of the 103 registered jobs also run in threads of the serving process.
By their descriptions they send a few statements or wait for GitHub, and hold the interpreter for a few ms a pass at most (**guess**; their code was not read line by line):

- **Every 1 to 5 s:** `github_budgets.fold`, `pulls.sync_overview`, `workitems.follow`, `automation.rules`, `automerge.hub_decide`, `billing.settle`, `pulls.page_link`, `stream.presence_expire`.
- **Every 10 or 15 s:** `coordinator.writes`, `github_budgets.hub_meter`, `merging.execute`, `models.dfx_keys`, `monitoring.session_counts`, `orgs.access_totals`, `prflow.ready`, `records.contained`, `records.outside_light`, `records.outside_merge`, `records.outside_write`, `requests.expire`, `failover.sweep`, `health.backup_state`, `monitor.sweep`.
- **Every 30 s:** `deliveryledger.compare`, `device.decision_carry`, `earlystop.decide`, `failover.watchdog`, `health.memory_release`, `images.loop`, `movedtarget.decide`, `operations.expire`, `prflow.dispatch`, `prflow.live`, `prompts.route_starts`, `release.facts`, `release.overview`, `release.trust`, `sessions.overflow`.
- **Every 60 s:** `agents.restore_bound`, `attention.backfill`, `attention.recheck`, `audit.checkpoint`, `autofix.sweep`, `centralbuilds.loop`, `contexts.pr_watch_outcomes`, `contexts.pr_watch_untold`, `contexts.pulls_done`, `deploy.attention`, `health.restarts`, `health.subscription_state`, `invites.expire_packages`, `launcher.expire`, `milestones.evaluate`, `pulls.linked`, `pulls.merge_obligations`, `pulls.open_history`, `request_nonce.purge`, `runplace.switched_off`, `storage.textfile`, `supervision.sweep`, `urgency.sweep`.
- **Every 150 s to 10 min:** `glance.stages`, `agents.unclaimed_purge`, `auth.orphan_registrations`, `dates.due`, `dfx_app.verify`, `monitoring.rollup`, `subscriptions.prune_history`, `subscriptions.prune_steps`, `attachments.expire`, `contexts.expire`, `outbox.prune_receipts`, `pulls.sync_repos`.
- **Every hour:** `auth.ceremony_purge`, `credentials.prune_notices`, `device.bind_context`, `notifications.bind_context`, `orgs.fill_member_spans`, `push.bind_context`, `storage.context_retention`, `usage.bind_config`.

`health.memory_release` calls the C library through `ctypes`, which gives the lock up for the call.

The hub writes no log line with the duration of a job's pass, only its failure.
On a test hub, `scripts/probes/measure_job_threads.py` records it; passes of 11 to 393 ms with their waits were seen there ([F-PR2196](../../hub-call-inventory/F-PR2196.md)).

## Requests

| Work | Where it runs | Time |
|---|---|---|
| `GET /v1/device/state`, called by every device | Request thread; its JSON as in the last row | **Measured**: 43 to 54 ms warm, 33.1 ms of it in statements, so 10 to 21 ms outside them ([V1](../../hub-call-inventory/V1.md)) |
| `GET /v1/platform/fleet` | Request thread; readers at the same time share one computation and one encoded answer | **Measured**: an answer of 2.7 MB at 20 times the platform's devices ([V43](../../hub-call-inventory/V43.md)). **Estimate**: some 10 ms in one JSON call |
| The monitoring overview | Request thread | **Measured**: 43.3 ms of Python in the slowest request ([V57](../../hub-call-inventory/V57.md)) |
| `GET /v1/me/subscriptions/summary` | Request thread, encoded there too | **Measured**: 0.45 s of computing for 200 subscriptions over 90 days (`subscriptions/summary.py`); since then the page reads stored steps in pages |
| Requests that decide a model access or rank devices (`POST /v1/tasks`, `room`) | Request thread | **Measured**: as in the jobs, 49 to 66 ms and about 25 ms |
| `POST /v1/github/webhooks` | Request thread for the signature | **Measured**: 1 MiB with a wrong signature at most 10.5 ms in all |
| Sign-in of every signed request: SHA-256 of the body and the signature check | **Event loop** (`auth/gate.py`, `verify_with`) | **Estimate**: about 0.05 ms and the hash, more for a large body |
| Signature of every answer to a signed request | **Event loop** (`http/pipeline.py`) | **Guess**: under 0.1 ms and the hash |
| JSON of an answer a route returns as plain data | **Event loop**, in one C call; only a few routes encode in a thread | **Estimate**: some ms per MB, for every route with a large answer |

The hub compresses no answer.
The chain of the audit log is recomputed in no request since #1312.

## Threads and the event loop

| Thread | Number | Work |
|---|---|---|
| Event loop | 1 | Every request's entry and exit, the table above, the frames of open pages and the hints to devices, one small JSON text each |
| `agent-hub-device` | cores + 4 | Requests of devices, also the pushes |
| `agent-hub-worker` | cores + 4 | All other requests |
| `agent-hub-job` | at most 5 | The jobs |
| `notifications` | 1 | Notifications and, since #2742, the `session` frames of a push |
| `scheduler`, `push`, `modes-chooser`, `invites-signal`, `device-reconcile` | 1 each | Work after a request; `scheduler` ranks devices as the job does |
| Bus listener and sender | 1 each | JSON of every frame; each hub process reads every frame |
| `agent-hub-load-watch` | 1 | Two samples a second, negligible |

**The garbage collector** runs in whichever thread allocates and holds the lock until it is done.
A full collection took 22 ms in a test process ([V1](../../hub-call-inventory/V1.md)); the served hub freezes its start heap (ADR-1300), so there it has less to walk.
In the runs of this measurement its pauses inside one push added up to 25.6 ms at most.

## What exists for work outside the serving process

- **No process pool and no job process.**
- **Commands of their own.**
  `agent-hub` subcommands run as separate processes, among them the check of the audit chain, the rebuild of the reports and the exports.
- **An app without jobs.**
  `create_app(run_jobs=False)` serves without the job runner; no command and no setting offers it, only code can.
- **Two hub processes side by side** are provided for: frames go through PostgreSQL (`stream/bus.py`), and many jobs, among them `audit.verify`, `reports.project` and `ghmirror.project`, take a lock so that only one process runs them.
- **PostgreSQL itself**: some computations already moved into a statement, for example those of the fleet.

So a second process that runs jobs and serves no request looks possible; it is not built, and these points are open:

- Some jobs belong to the serving process and must stay: the `bind_context` jobs, `usage.bind_config`, `release.trust`, `github_budgets.hub_meter`, `health.*` and `subscriptions.warm_signatures`, which fill its memory or measure it.
- Jobs that call signals inside the process, such as `billing.settle`, need a check of each signal first.
- `audit.verify` would be the first to move: it computes the most, and it has a lock and a command of its own already.
- Work inside requests does not move with the jobs.

## The measurement in production that names the holder

A profile of the hub's process that samples only the thread that holds the interpreter lock, for 60 seconds, taken while pushes are slow:

```bash
py-spy record --pid <pid of agent-hub> --gil --threads --nonblocking --rate 100 --duration 60 --format raw --output hub-gil.txt
```

- Its output names threads, functions, files and lines; the thread's name tells a job, a device request and another request apart.
- It must run without `--locals`, so no value of a variable leaves the process.
- `--nonblocking` does not stop the hub.
- py-spy is in the repository only for the guest and the runner ([runbook](../../runbooks/profiling.md)), not for the hub, so a person with access to the hub's host has to run it.
- 60 seconds hold at least one pass of nearly every job that runs once a minute or more often.
  They need not hold the daily walk of `audit.verify`, nor the jobs with longer intervals; if the first profile shows no clear holder, a second one during that walk is the next step.

The production log shows today only that something held the interpreter, not what: `hub.load` with the lag of the event loop, `hub.stall` with the stack of the event loop's thread, `hub.slow` with the waits of one request.
