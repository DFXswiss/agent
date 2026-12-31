# What can hold the hub's interpreter: the candidates for the busy thread

[The measurement of `POST /v1/device/outbox`](../outbox-push.md) shows that a push goes over 100 ms when another thread of the hub computes.
This list names the code that can be that thread.

**It is derived from the code at 6720036b and from figures the repository already holds.**
How busy the threads are in production at night is measured; **which function runs in a burst is not**.
What would decide it is [at the end](#what-would-name-the-holder).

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

## What production shows at night

[The figures](../outbox-push.md#the-interpreter-in-production-at-night) were read from `/proc` on 2026-12-25 at 03:36 CET:

- No thread is busy permanently.
- In 15 % of the windows of about 50 ms the threads together used more than 80 % of one core.
- One pool thread returns with 30 to 44 ms about every 1.4 s; the event loop never appeared among the long stretches.
- Not shown: the load by day, and which function runs in a burst.

## The thread that returns about every 1.4 s

**No job, loop or timer of the hub has an interval of 1.4 s.**
A job waits its interval after each pass (`src/agent_hub/jobs/runner.py`, `_loop`), so it returns after the interval plus the length of the pass.
A job of 1 s whose pass lasts about 0.4 s therefore returns about every 1.4 s.
Work that many devices ask for can give the same beat.

The candidates, the likeliest first; the order is a judgement from the code, and none of them is proven.
Paths are below `src/agent_hub/`:

- `pulls.read` (`pulls/reader.py`, `_pass`; facts in `automerge/hubfacts.py`, `build`)
  - Interval: 1 s.
  - What it computes: Parses GitHub's answers, compares pages of up to 100 pull requests with the kept rows, builds the merge facts of due pull requests.
  - Does the beat fit: Yes, if a pass lasts about 0.4 s; facts are built again after 300 or 480 s, so with some hundred open pull requests nearly every pass has work.
  - Do 30 to 44 ms fit: Plausible: large JSON and comparisons in one go; not measured.
  - How sure: Medium, the first to check.
- Budget reports: `github_budgets.fold` (`github_budgets/jobs.py`, `github_budgets/store.py`) and its request `POST /v1/device/github-budgets`
  - Interval: 1 s; each reporting device every 10 s.
  - What it computes: Parses and merges the budgets, labels and session counts of each report.
  - Does the beat fit: Yes, with about 7 reporting devices; their number in production is not known.
  - Do 30 to 44 ms fit: Only near the largest report: there a whole fold took 39 to 88 ms at most and a request 33 to 49 ms, both with their statements ([V65](../../hub-call-inventory/V65.md), [M70](../../hub-call-inventory/M70.md)); a usual report is much smaller.
  - How sure: Low to medium.
- `workflows.moves` (`workflows/moves.py`, `reconcile`)
  - Interval: 1 s.
  - What it computes: Checks the next 20 topics in every pass, one statement per status, also when nothing changed.
  - Does the beat fit: Yes, with many statuses: about 17 ms a topic with 302 of them ([M-PR2190](../../hub-call-inventory/M-PR2190.md)), so about 0.34 s a pass.
  - Do 30 to 44 ms fit: Hardly: in a trial about 44 % of its time was computing (12.7 to 13.9 ms of 28.7 to 31.7 ms for 720 statements), and it takes turns with PostgreSQL.
  - How sure: Low to medium.
- `ghmirror.project` (`ghmirror/projector.py`), `webhooks.relay` (`webhooks/relay.py`)
  - Interval: 1 s.
  - What it computes: Parse each stored GitHub delivery.
  - Does the beat fit: Only while deliveries keep coming.
  - Do 30 to 44 ms fit: Only for several or large deliveries at once.
  - How sure: Low.
- `GET /v1/device/state`
  - Interval: 30 s per device.
  - What it computes: The state of a device.
  - Does the beat fit: Yes, with about 21 devices.
  - Do 30 to 44 ms fit: No: 10 to 21 ms outside statements ([V1](../../hub-call-inventory/V1.md)).
  - How sure: Low.
- `tasks.counts` (`tasks/kept.py`)
  - Interval: 1 s.
  - What it computes: Counts marked tasks.
  - Does the beat fit: Only while a pass lasts about 0.4 s.
  - Do 30 to 44 ms fit: No: almost all of it is in PostgreSQL.
  - How sure: Low.

Ruled out from the code:

- `pulls.sync_overview` and `workitems.follow` (1 s) send one or two cheap statements when idle.
- `ciplace.place` (2 s) and all slower jobs return too seldom on their own; `audit.verify` returns every 10 s or more.
- The bus listener (0.25 s), the load watch (0.5 s) and the flush of the read log (5 s) have another beat.
- The workers for signals (`scheduler`, `push`, `notifications` and the others) have no beat of their own; their work follows requests.

A stretch was reported when one thread took over 60 % of a window, which is about 30 ms.
So the lower end of 30 to 44 ms comes partly from the way of measuring, and shorter work would not have been seen.

## The strongest candidates for a long hold

These can hold the interpreter longer than the bursts seen at night, for example by day.
In the order in which I would look for them, a judgement from the code:

1. `audit.verify`: recomputes the hash chain row by row, for seconds at a time; the whole chain once a day, not seen in the 32 s at night.
2. The ranking of devices and the decision of the model access: in `scheduler.reschedule`, `ciplace.place`, the `models.access_*` jobs and in requests.
3. `monitoring.metrics_frames`: by its design up to a quarter of a core.
4. Large answers: the state of a device, the fleet, the monitoring overview, the subscriptions' summary.
5. `reports.project` and `ghmirror.project` when many rows or deliveries arrive.

Several middling ones at the same time have the same effect as one long one; up to five jobs run at once (`jobs/runner.py`, `job_workers`).

## Jobs that compute in Python

Each runs in a thread of the serving process (`agent-hub-job`), none in the event loop and none in a process of its own.

- `audit.verify`
  - Every: 10 s.
  - What it computes: Canonical JSON and SHA-256 of every audit row, 500 rows a step, up to 5 s a pass with 50 ms between steps; the whole chain once in 24 h, else only new rows.
  - Python time: **Measured**: slowest step 35.8 ms with its statements (`audit/verification.py`).
    **Estimate**: at most 2.1 s of a 5 s pass.
- `scheduler.reschedule`
  - Every: 15 s.
  - What it computes: Ranks the devices for every waiting session and decides its model access.
  - Python time: **Measured**: ranking 303 devices about 25 ms ([M71](../../hub-call-inventory/M71.md)); the access decision at 1,000 candidates 49 to 66 ms with its statements ([V7](../../hub-call-inventory/V7.md)).
    **Estimate**: up to about 90 ms per waiting session at that size.
- `ciplace.place`
  - Every: 2 s.
  - What it computes: The same ranking for every waiting CI check.
  - Python time: **Estimate**: about 25 ms per check at 303 devices.
- `models.access_review`, `models.access_pending`, `models.access_children`
  - Every: 60 s, 30 s.
  - What it computes: The access decision for each session they look at.
  - Python time: **Estimate**: as above, per session.
- `monitoring.metrics_frames`
  - Every: 15 s.
  - What it computes: The frames of all fresh devices, sessions and VMs, 100 at a time, a pause of three times the slice after each.
  - Python time: At most a quarter of a core by design.
    **Measured**: before the slices a run raised a request beside it from 54-65 to 118-180 ms (#2152).
- `reports.project`
  - Every: 5 s.
  - What it computes: The report rows of each new audit row, up to 5,000 read and 500 applied a step, up to 2 s a pass.
  - Python time: **Measured**: 145 s for 2,000,000 rows (`reports/projection.py`).
    **Estimate**: about 36 ms per 500 rows.
- `ghmirror.project`
  - Every: 1 s.
  - What it computes: Parses each stored GitHub delivery and builds its facts and digests, up to 500 a pass without a pause.
  - Python time: **Guess**: under 1 ms a delivery, up to some 100 ms after a burst.
- `webhooks.relay`
  - Every: 1 s.
  - What it computes: Reads, seals and hands on each new delivery.
  - Python time: **Guess**: under 1 ms a delivery.
- `ghmirror.compare`
  - Every: 30 s.
  - What it computes: Compares up to 2,000 mirrored rows with the reader's.
  - Python time: **Guess**: some 10 ms a pass.
- `workflows.moves`
  - Every: 1 s.
  - What it computes: Moves the tasks of a changed workflow, 200 a step, 10 ms between steps; without a change it still checks 20 topics a pass.
  - Python time: **Measured**: a step 69 to 77 ms in the median with its statements (`workflows/moves.py`).
- `subscriptions.warm_signatures`
  - Every: 1 h and after the start.
  - What it computes: One signature check for each stored subscription record not checked yet, 200 a transaction, no pause.
  - Python time: **Measured**: 1,000 checks about 40 ms ([V7](../../hub-call-inventory/V7.md)).
    **Estimate**: up to 330 ms at its limit of 8,192, only after a start.
- `subscriptions.fill_steps`
  - Every: 10 s.
  - What it computes: The steps of older samples, until they are all written.
  - Python time: **Measured**: a step at most 9.15 ms with its statements.
- `subscriptions.fill_gaps`
  - Every: 5 s.
  - What it computes: The steps of a sample a request wrote only near the sample, up to 20 samples a pass with a pause of 50 ms after each.
  - Python time: **Measured**: a step of a token file after a gap of 90 days 25.7 to 38.6 ms with its statements, of it 10 to 24 ms the upsert ([F-PR2792](../../hub-call-inventory/F-PR2792.md)).
- `tasks.counts`
  - Every: 1 s.
  - What it computes: Counts tasks, almost all of it in PostgreSQL.
  - Python time: **Measured**: a backfill step up to 65.6 ms with its statements ([M-PR2196](../../hub-call-inventory/M-PR2196.md)).
    **Guess**: a few ms of it Python.
- `prflow.shadow`, `evaluation.decide`
  - Every: 60 s.
  - What it computes: Assess up to 200 and 100 open pull requests, each in its own transaction.
  - Python time: **Guess**: a few ms each, up to some 100 ms a pass in small parts.
- `coordinator.sweep`, `openpulls.sweep`
  - Every: 60 s.
  - What it computes: Decide up to 500 tasks and 500 pull requests, each in its own transaction.
  - Python time: **Guess**: as above.
- `contexts.pr_outcomes_compare`
  - Every: 5 min.
  - What it computes: Derives and compares the outcome of every covered link, 250 a page.
  - Python time: **Guess**: some 10 ms a page.
- `pulls.read`
  - Every: 1 s.
  - What it computes: GitHub's answers for the open pull requests, in an event loop of its own inside its thread.
  - Python time: **Guess**: some ms per answer, more for a large one.
- `audit.event_batch`
  - Every: 60 s.
  - What it computes: One audit row for the new events of each scope, up to 500 scopes.
  - Python time: **Guess**: some 10 ms a pass.
- `capacity.rebalance`
  - Every: 15 s.
  - What it computes: Looks for sessions to move away from short devices.
  - Python time: **Guess**: some ms while no device is short.

## The other jobs

The other 84 of the 107 registered jobs also run in threads of the serving process.
By their descriptions they send a few statements or wait for GitHub, and hold the interpreter for a few ms a pass at most (**guess**; their code was not read line by line):

- **Every 1 to 5 s:** `github_budgets.fold`, `pulls.sync_overview`, `workitems.follow`, `automation.rules`, `automerge.hub_decide`, `billing.settle`, `pulls.page_link`, `stream.presence_expire`.
- **Every 10 or 15 s:** `coordinator.writes`, `costs.days`, `github_budgets.hub_meter`, `merging.execute`, `models.dfx_keys`, `monitoring.session_counts`, `orgs.access_totals`, `prflow.ready`, `records.contained`, `records.outside_light`, `records.outside_merge`, `records.outside_write`, `requests.expire`, `failover.sweep`, `health.backup_state`, `monitor.sweep`.
- **Every 30 s:** `deliveryledger.compare`, `device.decision_carry`, `earlystop.decide`, `failover.watchdog`, `health.memory_release`, `images.loop`, `movedtarget.decide`, `operations.expire`, `prflow.dispatch`, `prflow.live`, `prompts.route_starts`, `release.facts`, `release.overview`, `release.review_close`, `release.trust`, `sessions.overflow`.
- **Every 60 s:** `agents.restore_bound`, `attention.backfill`, `attention.recheck`, `audit.checkpoint`, `autofix.sweep`, `centralbuilds.loop`, `contexts.pr_watch_outcomes`, `contexts.pr_watch_untold`, `contexts.pulls_done`, `deploy.attention`.
- **Also every 60 s:** `health.restarts`, `health.subscription_state`, `invites.expire_packages`, `launcher.expire`, `milestones.evaluate`, `pulls.linked`, `pulls.merge_obligations`, `pulls.open_history`, `request_nonce.purge`, `runplace.switched_off`, `storage.textfile`, `supervision.sweep`, `urgency.sweep`.
- **Every 150 s to 10 min:** `glance.stages`, `agents.unclaimed_purge`, `auth.orphan_registrations`, `dates.due`, `dfx_app.verify`, `monitoring.rollup`, `subscriptions.prune_history`, `subscriptions.prune_steps`, `attachments.expire`, `contexts.expire`, `outbox.prune_receipts`, `pulls.sync_repos`.
- **Every hour:** `auth.ceremony_purge`, `credentials.prune_notices`, `device.bind_context`, `notifications.bind_context`, `orgs.fill_member_spans`, `push.bind_context`, `storage.context_retention`, `usage.bind_config`.
- **Every day:** `costs.openers`.

`health.memory_release` calls the C library through `ctypes`, which gives the lock up for the call.

The hub writes no log line with the duration of a job's pass, only its failure.
On a test hub, `scripts/probes/measure_job_threads.py` records it; passes of 11 to 393 ms with their waits were seen there ([F-PR2196](../../hub-call-inventory/F-PR2196.md)).

## Requests

- `GET /v1/device/state`, called by every device
  - Where it runs: Request thread; its JSON as in the last row.
  - Time: **Measured**: 43 to 54 ms warm, 33.1 ms of it in statements, so 10 to 21 ms outside them ([V1](../../hub-call-inventory/V1.md)).
- `GET /v1/platform/fleet`
  - Where it runs: Request thread; readers at the same time share one computation and one encoded answer.
  - Time: **Measured**: an answer of 2.7 MB at 20 times the platform's devices ([V43](../../hub-call-inventory/V43.md)).
    **Estimate**: some 10 ms in one JSON call.
- The monitoring overview
  - Where it runs: Request thread.
  - Time: **Measured**: 43.3 ms of Python in the slowest request ([V57](../../hub-call-inventory/M-PR4525.md)).
- `GET /v1/me/subscriptions/summary`
  - Where it runs: Request thread, encoded there too.
  - Time: **Measured**: 0.45 s of computing for 200 subscriptions over 90 days (`subscriptions/summary.py`); since then the page reads stored steps in pages.
- Requests that decide a model access or rank devices (`POST /v1/tasks`, `room`)
  - Where it runs: Request thread.
  - Time: **Measured**: as in the jobs, 49 to 66 ms and about 25 ms.
- `POST /v1/github/webhooks`
  - Where it runs: Request thread for the signature.
  - Time: **Measured**: 1 MiB with a wrong signature at most 10.5 ms in all.
- Sign-in of every signed request: SHA-256 of the body and the signature check
  - Where it runs: **Event loop** (`auth/gate.py`, `verify_with`).
  - Time: **Estimate**: about 0.05 ms and the hash, more for a large body.
- Signature of every answer to a signed request
  - Where it runs: **Event loop** (`http/pipeline.py`).
  - Time: **Guess**: under 0.1 ms and the hash.
- JSON of an answer a route returns as plain data
  - Where it runs: **Event loop**, in one C call; only a few routes encode in a thread.
  - Time: **Estimate**: some ms per MB, for every route with a large answer.

The hub compresses no answer.
The chain of the audit log is recomputed in no request since #1312.

## Threads and the event loop

- Event loop
  - Number: 1.
  - Work: Every request's entry and exit, the table above, the frames of open pages and the hints to devices, one small JSON text each.
- `agent-hub-device`
  - Number: cores + 4.
  - Work: Requests of devices; at the time of this measurement also the pushes, which have threads of their own since (`agent-hub-report`, cores + 4).
- `agent-hub-worker`
  - Number: cores + 4.
  - Work: All other requests.
- `agent-hub-job`
  - Number: at most 5.
  - Work: The jobs.
- `notifications`
  - Number: 1.
  - Work: Notifications and, since #2742, the `session` frames of a push.
- `scheduler`, `push`, `modes-chooser`, `invites-signal`, `device-reconcile`
  - Number: 1 each.
  - Work: Work after a request; `scheduler` ranks devices as the job does.
- Bus listener and sender
  - Number: 1 each.
  - Work: JSON of every frame; each hub process reads every frame.
- `agent-hub-load-watch`
  - Number: 1.
  - Work: Two samples a second, negligible.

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

A process for the jobs alone does not exist and is not planned now.
It would be proposed only if #2708 and #2742 together miss 100 ms beside the bursts measured at night.
What the code says about it:

- Some jobs belong to the serving process: the `bind_context` jobs, `usage.bind_config`, `release.trust`, `github_budgets.hub_meter`, `health.*` and `subscriptions.warm_signatures` fill its memory or measure it.
- Jobs such as `billing.settle` call signals inside the process.
- Work inside requests would stay where it is.

## What would name the holder

Nothing is installed on the production host, so no profiler runs there.
The name of a thread in `/proc/<pid>/task/<tid>/comm` does not help: the hub runs on Python 3.12, which does not pass the names of its threads to the kernel, and the hub does not set them itself.

These readings need nothing new:

1. **The hub's own counters.**
   `agent_hub_statements_total` and `agent_hub_statement_seconds_total` carry the owner of each statement, for a job `job <name>`.
   The growth of a statement that a job sends once a pass gives its passes per second; a job that returns every 1.4 s shows about 0.71.
   `agent_hub_request_duration_seconds_count` gives the same for `POST /v1/device/github-budgets` and `GET /v1/device/state`.
   This shows who has the beat, not who computes.
2. **`/proc` and `pg_stat_activity` together.**
   While the windows are read as before, the last statement of each hub connection is read several times a second.
   The statements just before and after a burst name the job.
3. **The thread's number.**
   Whether the bursts always come from the same thread or change among several tells a worker of one thread from a pool.
4. **The hub's log.**
   `pulls.facts built=` names each pass of `pulls.read` that built facts, with its seconds.

The first reading alone can rule out most candidates; the first two together should name the job.

The production log shows today only that something held the interpreter, not what: `hub.load` with the lag of the event loop, `hub.stall` with the stack of the event loop's thread, `hub.slow` with the waits of one request.
