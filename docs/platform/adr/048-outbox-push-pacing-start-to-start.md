# ADR-048: Outbox pushes are paced start to start; the hub paces each device with a token bucket

Status: Accepted (2026-11-23); amended by ADR-050 (a late push is sent once more); amended 2026-12-30, 2026-12-31, 2027-01-01 and 2027-01-02 (the sections "Amendment: …" below)

- [KONZEPT](../KONZEPT.md): §6, §14.6
- Deviates from DESIGN.md: no
- Summary: Outbox pushes are paced start to start (100 ms); the hub paces each device with a token bucket

## Context
- PERF-03 (07-testing.md §2.2) requires runner outbox write → browser frame p95 < 300 ms on every topology and while
  30 sessions write (PERF-05).
  That percentile above 100 ms is open as a place under rule [E-87](../KONZEPT.md#e-87) until the owner decides or its repair is merged ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) sections 6 and 9).
  The final performance measurement (PFM-01, decisions PFM-01 items 8 and 12) missed it on
  T2 (354 ms, wireless link between the devices) and under PERF-05 (483 ms); T1 passed with 270 ms.
- The decomposition put the time on the way runner → hub, not on the hub → browser leg (p95 10–13 ms quiet): the
  specification allowed one push per 250 ms (05-runner.md §2.3, 03-api.md §1 and §6.1), the runner waited 250 ms from
  the **end** of the previous push, and the hub admitted one push per device every 250 ms counted by arrival, answering
  an earlier one with `429` and `Retry-After: 1`.
  An event waited up to 250 ms plus the push in flight and then
  travelled one push (p95 ≈ 237 ms + 1.95 × push duration).
  Under PERF-05 each push carried about 100 items and took
  about 100 ms at the hub.
- The concept asks for synchronisation "with as little delay as possible" (R-6.2: outbox push on every new item).
  The
  owner of the specification decided (KOR-13) that the product becomes faster: the bound and the measuring point of
  PERF-03 stay, the wireless link stays part of T2.

## Decision
1. **Runner: leading edge, start to start.**
   A push starts at once when an item is due and no push started within the
   last interval; otherwise it starts one interval after the **start** of the previous push.
   Items committed while a
   push is on the way are collected and leave together with the next push (the batch is read again after a wait).
   At most one push is on the way (one lock for the push loop, the reconnect drain and the shutdown flush).
   The
   interval is **100 ms** (`agent_runner.sync.push.MIN_INTERVAL_S`).
   Batch limits (500 items, 4 MiB), order, scope
   queues (ADR-047), sealing before sending, backoff and the handling of `429`, `409` and transport errors are
   unchanged; after a refused or failed push the loop waits the whole `Retry-After` or backoff even when new items
   are written meanwhile (only the idle wait ends on a new item).
   A restarted runner remembers no interval and pushes
   at once.
2. **Hub: token bucket per device.**
   The outbox admits the pushes of a device with a token bucket of rate one push per
   100 ms and a reserve of **10** pushes (`agent_hub.outbox.pacing`: `MIN_INTERVAL_SECONDS`, `BURST`).
   A refused push is
   `429 rate_limited` with `Retry-After: 1`, is not processed and spends nothing.
   Pushes started at least 100 ms apart
   can arrive closer together when the way jitters; the reserve absorbs a spread of travel times up to 900 ms, so a
   conforming runner never sees `429`, while a device that pushes faster for good is held to ten pushes per second.
   The pacer stays per hub process and keeps at most 100 000 devices.
3. **Choice of the interval by measurement.**
   Candidates 100 ms and 50 ms; the larger interval is taken when it keeps
   PERF-03 p95 ≤ 240 ms (20 % below the bound) on T1, on T2 and under PERF-05, because a larger interval means fewer,
   larger pushes and less load at the hub.
   The measurements are in `docs/platform/performance/results.md` (agent-core)
   and the decisions KOR-13.
   That percentile above 100 ms is open as a place under rule [E-87](../KONZEPT.md#e-87) until the owner decides or its repair is merged ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) sections 6 and 9).
4. **General device limit.**
   At the full rate a device sends at most 600 pushes per minute plus the reserve of 10; the
   general limit of 6000 requests per minute and device key (03-api.md §1) keeps more than 5000 for the other device
   requests (state, pulls, requests, operations; heartbeats go over the WebSocket) and is unchanged.
5. **Hub processing unchanged.**
   With pushes every 100 ms a push under PERF-05 carries a fraction of the earlier 100
   items, so the processing per push and the time until the frames go out after the commit shrink with it;
   `agent_hub.outbox.process` keeps its per-item semantics (KOR-13 measured before deciding).
6. **Order of updates.**
   The new hub admits old runners (one push per 250 ms is well inside the bucket).
   A new runner
   at an old hub would meet `429` (and wait a second each time).
   The hub is therefore updated before the runners
   (runbook `hub-operation.md` §1).

## Consequences
- An event waits at most one interval plus the push in flight; typical PERF-01/02 transitions no longer pay about
  0.25 s each.
- The hub receives up to 2.5 times as many pushes per device, each smaller; the per-push overhead (signature check,
  transaction, device row lock) is paid more often.
  Measured (decisions KOR-13): one writing session 6.6 pushes/s and
  about 4 % of one core for the hub process, 30 writing sessions on one device 8.8 pushes/s and 34 % of one core.
  The
  push rate follows the event rate (leading edge) and is capped at 10 per second and device, so the hub's push load
  grows with the number of busy devices, at most about 6 ms of hub CPU per push; a hub serving many busy devices at
  once needs a core per about 15–20 saturated devices for the pushes alone (one hub process, ADR-002).
- `contracts/api/device-outbox.request.json` describes the new pacing (description text only, `contracts/changes/KOR-13.md`).

## Alternatives considered
- Moving the measuring point of PERF-03 to the hub receive (R-6.9) or wiring T2: rejected by the specification owner.
- Start-to-start pacing at 250 ms with jitter tolerance: estimated p95 ≈ 305 ms on T2 (PFM-01), still missing.
- A push per item without any interval: unbounded request rate at the hub during terminal bursts.

## Deviation from DESIGN.md
None beyond ADR-001.

## Amendment: a batch fits what the hub stores of it

2026-12-30, a repair of the outbox push; it changes the batch limits of decision 1 for a device with a backlog.

Context: since [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) the hub stores at most four parts of a push and acknowledges those.
Since #5329 parts that hold no event and never wait for the audit lock have a bound of their own, four as well, so a push runs at most eight parts.
A part ends where an event meets an item that may wait for a lock, so for a queue that mixes events with session transitions, audit rows and operations four parts may be a few items.
The runner sent its next 500 items (at most 4 MiB) with every push all the same, and the hub read, checked and hashed all of them, the digests while it held the device's stream row.
So a push of a device with a backlog cost the most and moved the queue the least.

Decision:

1. After a push the hub stored only in part, the runner's next batch holds four times the stored items (`agent_runner.sync.push.BATCH_HEADROOM`), at least 32 (`BATCH_LEAST`).
2. Once the hub stored a batch of that full size completely, the next one holds up to the 500 items of decision 1 again; the limit of 4 MiB stays.
   The cost: a long run of items the hub would take as one part, behind a push of short parts, needs one push more than before, at least 100 ms.
   A slower growth, such as doubling, would need up to four pushes for it.
3. A `reseal` changes nothing, because it says nothing about the size.
   A restarted runner begins with 500 items.

Rejected:

- More parts per push at the hub: eight parts took longer than the maximum of the request allows (`agent_hub.outbox.process.PARTS`).
- A size the hub names in its answer: a new field of the contract for what `acked_through` says already.
- Sending exactly what was stored: the parts of two pushes differ in length, so the hub would often store less than it can.

## Amendment: events and reports share a part

2026-12-31, the repair of the backlog of 2026-12-30 and 2026-12-31 (task 01a2cba7); it changes which items the hub stores in one part, not the number of parts.

Context: a device registers an operation with a request of its own and reports its start, its result and its end through the outbox.
A result is an event, the start and the end are not, so every operation ended two parts and a push stored few items.
The devices with the most operations fell behind by up to ten minutes, and every operation waited at the hub for as long.
Each of these pushes also waited for the one audit lock of the hub with a connection of the device pool, so every other device call waited behind them.

Decision:

1. A part may hold events together with operation steps, session transitions and audit rows (`agent_hub.outbox.process.REPORTS`, at most `REPORTS_MOST` of these).
   It takes the audit lock before its first item and the scope heads last, the order of a registration.
   So the rule of ADR-1191 stays: no transaction waits for the audit lock while it holds a scope head.
2. An event with an audit row of its own shares a part when the device reports its own sessions with it (`JOINING_KINDS`).
   A `ci.check`, a prompt, a task field and every unknown kind still stand only beside events.
3. A step may name a result event that stands before it in the same part.
4. A push with an item whose kind may append an audit row, an event included, and a registration of an operation wait for their turn before they take a thread or a connection (`agent_hub.audit.turns`).
   At most two such pushes and six registrations run at a time per event loop, the steps of a start sent ahead (next amendment) counted among the registrations.
   The registrations had three turns until 2027-01-02 (#5533): that let about 86 a minute through, as many as arrived, so a queue never ended.
   Five reports of a device have two turns of their own since 2027-01-02 (#5504, `agent_hub.http.timing.WRITER_ROUTES`): the involvement in a pull request, its link, its watch, its outcome and the commit of a context.
   Every other device call that takes this lock has no turn and waits for it with its thread and its connection.
   Any other push begins without a turn, and that one of its items is refused, which leaves an audit row too, shows only while it runs.
   It takes the lock for that row without waiting; while another transaction holds the lock the part is rolled back, and the push gives its thread and its connection back and goes on with that part in its turn.
   The order of the locks is the same there: the rows of the organizations, the audit lock, the scope heads.
5. The tasks of the reported steps are settled once a part, after its last item, and a step sends its statements in two pipelines.
   Every answer the hub waits for behind the audit lock also costs a wait for the interpreter, so the lock is held for fewer of them.
   A task whose operation begins and ends in one part keeps no transition in between.
6. The `runtime` items of a charged device are read for and booked once a part, as those of every other device (`agent_hub.billing.charges`).
   Four of five items in production are of this kind, and each of them ran its own statements and ended a part beside an event.
   The items of a dedicated Mac stay as they were: they follow the rows of a booking.
7. The instructions of children on another device (`child_prompt`) share a part as well and count as reports (added on 2026-12-31).
   A device answers an instruction again with every reconcile while the hub still lists it, so a late outbox filled with these answers.
   Each run of them ended two parts: in five minutes of production they ended 341 of the 495 parts of the seven latest devices.
   A repeated answer sends no hint any more, because the hint made the other device reconcile and answer again.
8. The memory timeline of an ended job (`job_memory`) shares a part like a `metrics` item: it adds one row of its own device (added on 2026-12-31).

Rejected:

- Storing the events in a part of their own behind the reports: a step would name an event that is not stored yet, and the order of the queue would be broken.
- More connections for the device pool: the writers still wait for one lock, and the database runs at its limit of processors.
- More threads: the hub is one process whose interpreter runs one thread at a time.

## Amendment: a start passes the backlog

2027-01-01, the repair of the slow starts of that night (PR #5026); the order, the numbers and the acknowledgement of the outbox stay as they are.

Context: a start creates its guest session only after the hub took the session's `vm_ready` ([ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md)), so that nothing runs twice.
That report stood in the device's outbox behind every older item.
In the runner logs of 2027-01-01, 03:00 to 06:55 UTC, 71 starts on a device with a backlog took a median of 35 minutes from `model` to `sandbox`, at most 112; 65 starts on two devices without one took a median of about 21 seconds.
At the hub `vm_assigning` and `vm_ready` of two such starts were each booked in the same instant, about two hours after the session was made: they came together, as items of one late queue.

Decision:

1. A start that waits for the hub sends its steps `vm_assigning` and `vm_ready` at once in a request of their own (`POST /v1/device/outbox` with `ahead`), beside the push that is on the way.
   The wait itself stays: only the hub's answer, or the session's state at the hub, lets the guest session be made.
2. The steps keep their numbers and stay in the outbox.
   The hub moves no stream position for them, writes no receipt and asks for no missing item, so the gap rule, the replay and every other item are untouched.
3. The order within a session stays the outbox's: both steps go together, and a start with any other transition still waiting goes with the outbox alone.
4. The hub knows a step again by session, state, device time and device.
   The second copy changes nothing but the VM of an open session: it names the one the session lacks (#5730), and the copy of the step the session is still in, when the queue brings it, also corrects a former one (#5765).
   Once the session has gone on it is `replayed`, which says only that the hub has it, and the runner then reads the session's state.
   So a lost answer never turns into a confirmation of a session the hub ended meanwhile.
   Nor does a late one: once the device state or a refusal names the end of the session, no `ok` confirms it, in whichever order they come.
   After a `replayed` an `ok` counts only once the device state was read since then; a read that fails leaves the start waiting.
5. Such a step is marked (`hub.session_transition.ahead`).
   The hub measures how far a device's reports run behind by its newest transition, and a step on time would hide the delay.
6. The hub names `starts_ahead` in the device state, and a runner sends nothing ahead to a hub that does not.
   The hub part takes effect with the hub and changes nothing for older runners; the early request begins with the runner's release.

Rejected:

- Waiting a bounded time, or not at all: the guest session could then run on two devices (ADR-2928).
- Sending the steps with a new place in the queue: every item behind them is sealed with its number, and a push on the way may hold the old one.
- Reading the session's state more often: the hub does not know of the VM before the report, so it has nothing to say.
- An endpoint of its own: the same body, the same right, the same pacing and the same handlers as the outbox.
- Every session transition ahead: the later ones refer to events and operations that must reach the hub first, and nothing waits for them.
  The next amendment changes this for the steps of a start.
- Only a shorter backlog: the amendments above shorten it, but a device that was offline has one all the same.

## Amendment: every step of a start passes the backlog

2027-01-01 (PR #5364), the same evening; it extends the amendment above and changes none of its rules.

Context: with `vm_ready` on time and every later step behind the backlog, the hub read sessions as `vm_ready` for hours.
In the hub's audit of 2027-01-01 one session has `vm_ready` at 17:42:43 and `sandbox_ready`, `agent_starting`, `prompt_delivering` and `working` all at 20:18:13, while its device's queue ran about two and a half hours behind.
Eight sessions were stopped that evening as hanging; for each of them event batches had arrived after `vm_ready`.
Seven ran on devices whose later steps arrived 30 minutes to three hours late, and from the device of the eighth no later step arrived in the window read.
So they very probably worked; the kinds of these events were not read, so that is not proven.
People, a parent session and the watchdog do wait for these steps, and a start that failed kept its parent waiting as long.

Decision:

1. The steps after `vm_ready` go ahead as well: `sandbox_ready`, `agent_starting` and `prompt_delivering`, or the `failed` that ends a start at any step.
   They name no event and no operation, and the hub takes the older events of a session also after its end.
2. The first `working` stays in the outbox, like the end of its turn.
   Until the outbox catches up the hub reads a session that started as `prompt_delivering`: its VM, its sandbox and its agent are there, and nothing claims a turn the hub cannot prove.
3. Nothing on the device waits for the answer.
   The runner sends the steps while any other item waits in front of one of them, again after 10 s without an answer, and keeps them in the outbox.
   `failed` stays in the outbox alone while an item before it reports a prompt of the task as withdrawn or refused, or an instruction of the session as refused, since the hub hands the prompts of a failed start on.
   It stays there as well while the refusal of the session's model access waits before it, since the hub chooses the device of the next attempt by that refusal.
   The steps before it still go ahead.
   After a restart the runner takes up the starts whose steps wait in the outbox, and those the device state still names in a state of their start, of which only the failure may wait.
4. A `failed` comes ahead only for a session the hub reads in the start chain.
5. The hub names `start_steps_ahead` in the device state, since a hub of the amendment above refuses these steps.
6. The limits of the watchdog stay ([ADR-371](371-stuck-tasks-the-platform-repairs-itself.md)): it ends or places again a start that makes no progress, by the state the heartbeat names.

What goes ahead is decided in one place, `agent_runner.sync.outbox.passing`, from the order of the waiting items alone:

| What waits of the session, in this order | Goes ahead |
|---|---|
| steps of the start | the steps |
| steps, the first turn, and anything after it (its end, a later turn, a failure) | the steps |
| steps, `stopping` or any other transition that is no next step | the steps |
| steps, the failure of the start | the steps and the failure |
| steps, a withdrawn or refused prompt, a refused instruction or a refused model access, the failure | the steps |
| steps, the failure, such a report after it | the steps and the failure |
| a turn, its end or a later turn, the hub has the steps | nothing |
| a resume (`resuming`), alone or with the turn after it | nothing |
| the failure alone, the hub has the steps | the failure, which the hub takes only for a session it reads in its start |

It does not matter when an event is committed: while the steps wait, after they were read, during the request, after its answer, after a lost answer, after the queue caught up, or across a restart.
The steps stay true whatever follows them, and a repeated request reads the outbox anew.
`tests/platform/runner/sync/test_steps_ahead.py` holds the same table and runs the orders of a start at each of these moments.
It checks the row of a resume on `passing` alone, without these moments.

Rejected:

- The first `working` ahead: when its turn ends, the hub learns of the end only with the queue and would show a session that rests as work for as long as the device runs behind (KONZEPT E-106).
- The end of a turn ahead, so that a parent is woken at once: the parent's device closes the turn by the child's end mark and last outputs, which are events of the queue, so an early `idle` would wake nobody and name a turn as over whose result is missing.
  That delay ends only with the backlog.
- The steps of a resume ahead (added 2027-01-02): its `working` may not pass for the reason above, and `resuming` alone would do harm.
  The hub would read the session as `resuming` until the queue brings the turn and its end, also when the session rests again.
  While nothing else of the task works, waits or is unknown, the task would read `starting` for a main session, and `pending` with the cause `starting` for a subagent beside an idle main session.
  The watchdog would then judge it by the limit of a resume: a subagent its device names `idle` would end after 80 minutes at the earliest.
  It judges no subagent it reads as `suspended`; a suspended main session it judges only by a prompt that was not delivered.
  Nothing on the device waits for the hub's answer to `resuming`.
- The withdrawal or the refusal ahead together with the steps: the hub would have to recognise a repeated audit item as well, for a case that is rare.
- Shorter limits of the watchdog: on a device with a late queue they end sessions that work.
- Only reading the heartbeat's state for the display: the state of a session would then have two sources.

## Amendment: the session transitions of a part derive their tasks together

2027-01-01, the repair of the time a push waits for its turn (PR #5148); it extends decision 5 of "events and reports share a part" to the session transitions.

Context: two pushes run at a time, but both need the one audit lock, so they run nearly one after the other.
A push kept that lock for the derivation of a task and its attention record after every session transition, and the longest statement of a push is the one that reads what the record is derived from.
So the pushes behind it waited, and each of them had more items to store when its turn came.

Decision:

1. The tasks of the session transitions of a part are derived together with those of its operation steps, each task once, after the last item (`agent_hub.sessions.taskstate.settle_all`).
   The writes and reads of all of them go out in one pipeline.
2. No state a transition brought is skipped.
   Before a transition that takes a session of such a task to another state than the ones before it, the tasks left so far are derived.
   So a turn that begins and ends in one part still ends for the people who wait for it, and a task its agent reported done is booked before its next turn.
   The same holds before a step of an operation of such a task (PR #5604): an accepted operation that begins to execute puts a task at rest to work again.
   A session the transitions left at work is no exception (PR #5677): while its model requests are held or its device has failed, it waits, and while no access exists for it, it rests; the step would hide that wait or rest.
   For the same reason they are derived before a further session of the task begins to work, although both report the same state.
3. They are also derived before an item whose handler may read the derived task (`agent_hub.outbox.process.READS_NO_TASK` names those that do not).
4. A transition that ends its session, and an `idle` after which the task may move, derive their task at once, because what follows them reads it.
   A start sent ahead does so as well.

Rejected:

- More places for pushes: they would wait for the audit lock instead, each with a thread and a connection.
- Deriving the tasks after the commit: another call could read a session at rest in a task that works.
- Each task once per part whatever its sessions did: the end of a short turn would reach nobody.

## Amendment: more connections for the device calls

2027-01-02, for the reads of the devices; the order, the numbers and the acknowledgement of the outbox stay as they are.

Context: the amendment "events and reports share a part" rejected more connections, because the writers wait for one lock all the same.
That holds for the writers, not for the reads.
A writer holds its connection while it waits for the audit lock, so the reads of the devices shared the few that were left.
In the night to 2027-01-02, with the turns of the writers in place, 65 to 66 % of the requests in production took longer than 500 ms.
A slow `GET /v1/device/pull` took 2.0 s on average: 0.04 s in the database, the rest in the wait for a thread and a connection.

Decision:

1. The device pool has 18 connections instead of 10 (`agent_hub.db.pool.DEVICE_POOL_MAX`).
   The writers keep their turns (`agent_hub.audit.turns`), so the additional connections serve the reads.
2. The general pool stays at 10.
   The limit of at most 10 connections beyond the device pool (2026-12-18) is untouched.
3. A hub of the browser tests keeps 10 connections in its device pool, because several of them share one server ([HOT-21](../decisions/HOT-21.md)).

The processor was the other reason of the rejection, and it still holds for the writers: the hub computes in one interpreter, so more work beside a writer may lengthen the time it holds the lock.

Consequences, from the log of production (all requests of the hub):

- In the first two full minutes 7 % of the requests took longer than 500 ms, and the median fell from about 1.3 s to about 0.1 s.
  In the four minutes after that the share rose again, to 9 to 19 %, with a median of 0.12 to 0.24 s.
- Almost no request waits for a thread or a connection any more.
- The registrations of operations wait longer: their median was 2 to 12 s before and 21 to 43 s in these minutes.
  They wait for their turn at the audit lock, not for a connection.
  Fewer new ones arrived, about 75 a minute instead of about 95, and devices asked again for those that took longer than 30 s.
  Two restarts of the hub fell into that time, so the log does not separate their backlog from the effect of this change.
- The time a writer holds the audit lock is the limit that remains; this change does not shorten it.
- The database had 40 of its 100 connections in use.

## Amendment: a push that waits is answered at once

2027-01-02 (PR #5783), the repair of the requests that wait for a turn; the turns, the parts, the order, the numbers and the acknowledgement of the outbox stay as they are.

Context: at most two pushes run at a time, because all of them need the one audit lock, and a push of four full parts takes about a second by itself.
In a test VM twelve devices with a backlog of 360 items each sent 1,193 pushes: 42 of them took longer than 500 ms, all in the first 20 seconds, and the slowest waited about five seconds for its turn.
With as much other work as one core can do, 143 of 1,153 did.
The amendments above shortened the work behind the lock; the wait for a turn grows with the number of devices that have something to report, so no shorter part ends it.
A push that only brings telemetry needs no turn, but its answer waited for the same lock with the row of the write log.

Decision:

1. A device says with `later` that it takes the answer of a push later.
   The hub then stores the push as before and answers after 100 ms at the latest: with the push's own answer, or with `{queued: <id>}` (`agent_hub.outbox.later`).
   This is the accept and return of [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) section 4, in the form a log query has (`agent_hub.loki.pending`).
2. `queued` acknowledges nothing.
   The device keeps the items and its position and asks with the ID (`POST /v1/device/outbox/answer`), every 250 ms; the hub holds each ask for 200 ms at most.
   One push of a device is on the way at a time, as before, so the next one leaves only after the answer of this one.
3. The answer lies in the memory of the hub's process, for 60 seconds after the push ended.
   After a restart of the hub the ID is unknown, the device sends the items again, and those that were stored are `replayed`.
4. A copy of a push that still runs gets the ID of that push and starts nothing.
   A push that ended is never answered from memory to a copy: an old `ok` would confirm a start the hub has ended since.
5. A push with `ahead` is answered the same way.
6. The write log's first row of both routes waits for its place in the chain while the lock is held (`agent_hub.audit.readwait.OUTBOX_ROUTES`), as that of other device calls does.
7. The hub names `outbox_answers_later` in the device state, and a runner sends `later` only to a hub that does.
   The requests of an older runner wait for their push as before, until its release.

The queue itself gets no shorter by this: an item reaches the hub when its push has its turn, as before, and its answer up to a quarter of a second later.
What ends is the request that stands open for that long.

Measured on 2027-01-02 in one test VM (8 CPUs, 16 GiB), twelve devices with a backlog of 360 items each, 120 seconds per load; the other work is threads in the hub's process that each want a whole core.
Without `later` the devices push as an older runner does.

| Other work | Call | Requests | Over 500 ms | Median | 99th percentile | Slowest |
|---|---|---|---|---|---|---|
| none | push without `later` | 1,187 | 51 | 121 ms | 3,815 ms | 6,153 ms |
| none | push with `later` | 1,182 | 0 | 106 ms | 179 ms | 234 ms |
| none | question for the answer | 762 | 0 | 9 ms | 222 ms | 234 ms |
| one thread | push without `later` | 1,169 | 45 | 172 ms | 4,560 ms | 8,232 ms |
| one thread | push with `later` | 1,161 | 0 | 125 ms | 252 ms | 294 ms |
| one thread | question for the answer | 891 | 0 | 30 ms | 233 ms | 270 ms |
| two threads | push without `later` | 1,042 | 165 | 254 ms | 10,082 ms | 17,147 ms |
| two threads | push with `later` | 1,046 | 0 | 149 ms | 417 ms | 484 ms |
| two threads | question for the answer | 1,321 | 0 | 87 ms | 267 ms | 303 ms |

Open: a single statement of a push can still take longer than 500 ms, after its request is answered.
It is the wait for the audit lock, and it was seen only beside other work in the hub's process.
Statements over 500 ms of all calls together, without and with `later`: 0 and 0 without other work, 3 and 4 beside one thread, 26 and 12 beside two.
With `later` two of the 4 were of pushes, the longest 1,480 ms; beside two threads the longest of a push was 2,257 ms (2,643 ms without `later`).

Rejected:

- A request for the answer that the hub holds until the push is stored: it would need a maximum above the 500 ms of [ADR-4525](4525-every-endpoint-has-its-own-maximum-response-time.md), and the wait would only have moved.
- Storing the items first and working on them afterwards: every item of every push would be written twice, and the results the runner needs, a refusal or a new epoch, come from the work.
- More turns: they would wait for the audit lock instead, each with a thread and a connection.
- An error answer to a push that waits: the device would send the same items again, which makes the queue longer.
- The answer over the WebSocket: a push works without one today, and a lost frame would need the same question.
