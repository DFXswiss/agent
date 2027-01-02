# ADR-1191: Every API call of the hub answers within 100 ms

Status: Accepted (2026-12-14; rule of the owner).
Amended by [ADR-4525](4525-every-endpoint-has-its-own-maximum-response-time.md) (2026-12-30): every endpoint has its own maximum, 500 ms by default, in place of the bound of 100 ms; the open calls of section 5 and the stricter bound of section 8 end.
This record keeps its text: where it says 100 ms, that bound held until 2026-12-30.
Supersedes nothing; the page budget of [06-web.md section 12.2a](../spec/06-web.md#122a-page-budget) stayed as it was and was the stricter bound where it applies.

- [KONZEPT](../KONZEPT.md): [E-87](../KONZEPT.md#e-87), [E-19](../KONZEPT.md#e-19), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: No API call of the hub may take longer than 100 ms, for every single request of every route.
  The measure runs from the moment the hub's server hands the request (request line and headers) to the application to the moment the hub hands the last byte of the answer to the transport, or, when the client leaves first, to the end of the hub's work on the request, receiving the body and every wait inside the hub included.
  Work that needs longer is rebuilt so that the call still answers within 100 ms; nothing raises the bound and nobody but the owner exempts a call.
  A call over the bound is a bug, repaired in its own pull request with figures before and after.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner set the rule on 2026-12-14, in the owner's words:

> es ist ganz simple, ein api call bei agent hub darf nie länger brauchen als 100ms, alle api calls oder datenbank sachen die einen längere verarbeitungszeit benötigen müssen umgebaut werden, alles was länger als 100ms zum antworten braucht ist verboten und muss repariert werden, bitte sicherstellen dass das als regel im projekt verankert wird und das es korrekt umgesetzt wird

The incident that led to it, as measured on 2026-12-14:

- One query on `hub.audit` (about 11.8 million rows) ran 5 to 16 s, in 8 requests at the same time.
- These requests held the whole connection pool of the hub process (10 connections).
- For about a minute every other request that needed a connection waited and ended in a pool timeout after 30 s.

What exists at the snapshot of section 6 and bears on the rule:

- The pool of the hub process, opened by `agent_hub.app` with `agent_hub.db.pool.open_pool`: 10 connections (the default `max_size` of `open_pool`) and 30 s of waiting for one (`agent_hub.app.POOL_OPEN_TIMEOUT_SECONDS`, passed to `open_pool` as `timeout`, which is the pool's wait for a connection as well as the wait of its opening).
- The hub's own time of an API answer to a signed-in caller of a route that needs a signed caller in the header `Server-Timing: hub;dur=<ms>` (`agent_hub.http.headers`): it runs from the request's arrival at that middleware until the response starts, before the body is sent; an anonymous answer and every answer of a route open to anonymous callers name none (06-web.md section 12.2a).
- The page budget (`CONTRIBUTING.md`, "Every page within 100 ms"; 06-web.md section 12.2a): a held page shows its content within 100 ms, and every request it waits for answers within 50 ms at the hub, checked by the volume gate for the pages of `HELD`.
- A statement timeout of 10 s for the task queries with `query`, `tz` or `group` (`agent_hub.tasks.query.STATEMENT_TIMEOUT_MS`, [03-api.md section 4.6](../spec/03-api.md#46-tasks-and-sessions), [ADR-906](906-work-management.md) §6).
- Tests, most of them marked `timing`, that hold single routes or the work behind them to time bounds, most of them longer than 100 ms or taken as a percentile; section 9 lists them.
- For the four read routes of the core pull requests (`agent_hub.pulls.routes`, [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 7), the histogram `agent_hub_pulls_read_seconds` (`agent_hub.pulls.metrics`), which the job `storage.textfile` writes into the hub's textfile every minute (`agent_hub.storage.textfile`).
  It is taken in the worker thread from just before the route's transaction opens to its end: the wait for a pool connection, the right's check and the statement count; receiving the request, the authentication, the wait for the worker thread and the encoding and sending of the answer do not.
  The alert rule `agent-hub-pulls-read-slow` fires when the 95th percentile of one of these routes stays above 100 ms for 10 minutes, and two tests marked `timing`, which CI runs (job `timing` of `.github/workflows/test.yml`), hold the 95th percentile of 200 calls of each route, or of the read behind it, below 100 ms (section 9).
- No other statement timeout of a request, no other metric of the duration of a hub request, no alarm for a single request over the bound and no test of the bound for every request of every route.

## Decision

### 1. The rule

Every API call of the hub answers within 100 ms.
Rule [E-87](../KONZEPT.md#e-87) holds it in the owner's words.
The rule says "never": one request over 100 ms breaks it.

### 2. What is measured

The measure starts when the hub has received the request line and the headers of the request: the moment the hub's server hands the request to the application.
It ends when the hub has handed the last byte of the answer to the transport.
When the client leaves before that, it ends when the hub stops working on that request, and the time up to that moment counts.
Everything between start and end counts: the time the request waits inside the hub before its handler runs (queued in the server after the hand-over, for a worker thread or for a database connection), receiving the request body, authentication, the read log and the write audit, every statement, every call to another system and the sending of the answer.
It is taken per route and for every single request.
Only the time of the network before the request line and headers reached the hub and after the last byte was handed to the transport does not count.
A median, a 95th or a 99th percentile is only an aid for reports, never the bound.
The header `Server-Timing` ends at the start of the response, so it is narrower than this measure and does not show that a call holds the rule; an anonymous answer and every answer of a route open to anonymous callers carry no such header at all.

### 3. Scope

The rule covers every route of the hub: the browser API, the device API, the routes the agent tool calls, the synchronization of the devices (outbox, pull, device state), the live channels and every other route under `/v1/` and outside it.
It also covers every database statement behind these routes.
A statement that alone needs longer than 100 ms breaks the rule, also when the route answers in time by chance.
Jobs of the hub that run outside a request are no calls, but they must not hold a connection, a lock or another resource a call needs so long that the call waits beyond the bound.

**Amendment (2026-12-23, #2267): the jobs' threads.**
A worker thread is such a resource.
Until #2267 every pass of a job ran on the default executor of the served hub's loop (`agent_hub.http.timing.TimedExecutor`, its general lane), whose threads also run the requests' work.
The loops of one interval began together, and while 35 passes of 5 ms or more began within 150 ms of each other a request of 13 ms in the database waited 155.6 ms for a thread (inventory [F-PR2196](../hub-call-inventory/F-PR2196.md)).
Since #2267 the job runner (`agent_hub.jobs.runner.JobRunner`) runs every pass on a pool of threads of its own, `agent-hub-job`, never on the requests' executor; the pass runs in a copy of the context that names the job, so its statements are still attributed to it.
The first pass of each loop waits an offset of its own below the smaller of the interval and the start window (`spread_offsets`), placed for all jobs together, each farthest from the passes of the jobs placed before it.
The window is 5 s and grows by one place of 76.9 ms for each job without a delay beyond 65 (`start_window`, since #3295); a delayed job that begins inside it takes a place there too.
No job starts later than its own interval after its delay, however wide the window is, so an interval holds only the places of 76.9 ms that fit into it: for example, at most 65 jobs without a delay that run every 5 s or more often keep them.
With the 89 jobs of #2267 no two first passes begin within 78 ms of each other and never more than two within 150 ms, and the jobs of one interval stay 89 ms apart or more in phase; after the first pass the cadence is the one before.
Since #2720 the offsets are places 76.9 ms apart (`OFFSET_STEP_SECONDS`), and each job takes the free place farthest from the others, because halving the widest gap put three first passes within 150 ms from the 90th job on.
With 102 jobs no two first passes, and no two passes of one interval in phase, begin within 76 ms of each other and never more than two first passes within 150 ms.
`JobRunner.stop` and `JobRunner.prepare` end the runner's threads; the stop waits for a running pass up to its grace period as before, and a pass still running after it ends on its own thread: while any pass runs, also one of a direct `run_once`, the threads are never joined on the event loop.
Only the jobs' passes move; everything else a job or the process hands over with `asyncio.to_thread` stays on the requests' executor, and the device lane is unchanged.
The jobs still share the general pool of connections with the requests (`agent_hub.db.pool.GENERAL_POOL_MAX`, 10).
So the runner has `job_workers()` threads: `timing.default_workers()`, at most `JOB_WORKERS_MAX`, half of that pool (5); with one connection per pass the jobs never hold more than half of the general pool, and the other half stays for the requests and the threads of the process.
That half is shared by the requests' general threads (`os.cpu_count() + 4`) and about seven process workers of one thread each (push, invites, modes, scheduler, notifications, device reconcile, subscription signatures), so on a host of several cores a request can still wait for a connection under load, as before #2267; #2267 does not change that.
Without that bound a host of 6 cores or more gives 10 or more threads, the passes held every connection of the general pool, and a request waited for one up to the pool's timeout.
A pass that holds two connections at once is not counted by the bound.
The bound counts every pass that still runs, also one a stop left on its thread after the grace period, and a job never runs two passes at once: a `start` after such a stop admits a new pass only once the stuck pass of its job ended and a thread of the bound is free, so a restart neither runs a job twice nor more passes at once than `job_workers()`.
#2267 measured the requests' wait for a connection while every job thread was busy and every pass first held a connection for 1.5 s (F-PR2196, as of 18786f5: all 1,000 requests answered within 30.7 ms, `pool_wait_ms` at most 2.1 while up to 9 of the general pool's 10 connections were unavailable for lending, lent or still being reset).
A pool of the jobs' own is decided on these figures.
The admission reserves a pass's slot in the same hold of its lock as the check, and a stopped runner keeps no job thread: a direct `run_once` a stop left waiting still runs, and the last outstanding direct pass ends the threads made for it.
Ending the runner's threads, by the stop or by the last direct pass after it, never cancels a pass they accepted, since a pass admitted within `job_workers()` may still wait for a thread to take it; only a loop the stop cancels takes its own pass that no thread took with it.
Before #2267 the same cell left 9 of 9 requests without an answer within 20 s on 1 core, and on 6 cores simulated 62 of 217 requests took over 100 ms, the slowest 13.4 s.

### 4. Rebuild, never exempt

Work that needs longer than 100 ms is rebuilt so that the call answers within the bound.
The allowed forms are:

- An index, or a better query, that makes the statement fast at the real volume.
- A figure the hub keeps up to date when the data changes, instead of computing it per request.
  It is kept in the database, as the rule "The frontend shows what the database holds" of `CONTRIBUTING.md` asks: no copy in memory that can differ from the database.
- A result prepared in the background and stored, which the call only reads.
- Accept and return: the call records the order and answers at once, and the client fetches the result later with a call of its own that also answers within the bound.
- A call to another system (GitHub, the log store, a mail server, any outside service) moved out of the request into a job, whose result the request reads.

Not allowed:

- Raising the bound, also for one route, one client or one environment.
- A list of exemptions that anyone other than the owner fills.
- Measuring something narrower than section 2: only the handler, only the statements, only the time to the first byte, or a percentile.
- Dropping data to be faster: deleting or no longer storing what the hub receives is forbidden by rule [E-66](../KONZEPT.md#e-66), because the software would do it of its own accord.
- Cutting what an answer contains below what the caller needs, so that a second call or a client computation has to make up for it.

A list answered without a page or with a large page, and a request that writes many rows, are ordinary calls of this rule.
They hold the bound at a volume like production's, or they are rebuilt: a page, a smaller batch, accept and return.
They are not among the calls of section 5, and no exemption applies to them.

### 5. Calls whose nature does not fit a 100 ms answer

Four kinds of calls cannot answer within 100 ms by their nature: a live channel that stays open, a held request or long poll that waits on purpose, a transfer that is large in bytes (a body or answer declared large by a limit, or a whole file in one answer), and a call to another system inside the request.
Only the owner decides an exemption for such a call; for a call to another system the way of section 4 (accept and return, or a job) is the proposal, and nothing here implies an exemption.
No exemption is granted by this decision.
Until the owner decides, each call listed below is open, with its reason and a proposal, in [part D of the concept file](../KONZEPT.md#d-offen) under rule E-87.
The list of each kind is derived from the code of the snapshot of section 6 with the searches named in the pull request that wrote it.
The live channels come from the streaming and WebSocket routes, the held requests from the waits inside requests, the large transfers from every route with a body limit above the default of 1 MiB, the chunk routes, every route that answers a file and the answers bounded in bytes, and the calls to another system from the outbound clients.
The calls of these kinds:

- `GET /v1/stream` (the browser live channel, server-sent events, 03-api.md section 5).
  - Reason: it stays open and sends frames as events arrive; a heartbeat every 15 s.
  - Proposal: the opening (time to the start of the response) and the preparation of every frame each within 100 ms; the time the channel stays open is no answer time.
- `GET /v1/device/ws` (the device WebSocket, 03-api.md section 6.2), the terminal channels `/v1/sessions/{session}/terminal/{request}` and `/v1/device/terminal/{request}` and the remote screen channels `/v1/vnc/{request}` and `/v1/device/vnc/{request}`.
  - Reason: WebSockets that stay open while the device or the person is connected; the terminal and remote screen channels wait up to 120 s for their other end (`agent_hub.vnc.relay.PAIR_SECONDS`, 05-runner.md).
  - Proposal: the upgrade answered and every received message handled within 100 ms.
- `POST /v1/me/host/poll` (the laptop bridge, 03-api.md section 4.1).
  - Reason: a long poll held up to 20 s (`agent_hub.hostbridge.routes.HOLD`) until a request of the user waits.
  - Proposal: a hint over an open channel instead of the held answer, or the hold counted as waiting and the work around it within 100 ms.
- `POST /v1/device/host/request` (the device's request of a host operation, 03-api.md section 6.1).
  - Reason: after the admission the hub holds the request up to 20 s (`agent_hub.hostbridge.routes.HOLD`, a look at the stored state every 0.5 s) until the bridge answered, and answers `pending` after that, so the device asks again.
  - Proposal: accept and return - the admission answers at once with `pending`, and the device asks for the outcome with calls that each answer within 100 ms, or the outcome reaches the device over its WebSocket.
- The routes that answer a whole file of the disk in one answer, without a bound on its size: `GET /downloads/runner/{name}` (`agent_hub.downloads.routes`: the runner package as a file answer, `latest.json` and its signature read whole) and the delivery of the web build (`agent_hub.static_routes`).
  The latter are `GET /assets/{name:path}` (a file answer of the build's files; the screens chunk alone is 519 KiB gzip by 06-web.md section 12.2a), `GET /build-manifest.json`, `GET /agents.md`, `GET /manifest.webmanifest`, `GET /sw.js`, `GET /icons/{name}`, the page `index.html` for every route of `SPA_ROUTES` and the catch-all `GET /{rest:path}` (the page with status 404), each read whole.
  - Reason: the whole file goes out in one answer, and its size is set by the file, not by a bound of the hub.
  - Proposal, for the owner to decide: the start of the response within 100 ms and the transfer bounded by the file's size and the network (narrower than section 2), or files small enough that the measure of section 2 stays within 100 ms.
- The chunked transfers: `PUT` and `GET` of `/v1/device/contexts/{object}/chunks/{index}`, `PUT` and `GET` of `/v1/workgroups/{wg}/attachments/{object}/chunks/{index}`, `GET /v1/device/attachments/{object}/chunks/{index}` and `GET /v1/tasks/{task}/logs/{object}/chunks/{index}`.
  - Reason: a chunk of a context holds up to 2 MiB of plaintext (`agent_hub.crypto.context.CHUNK_BYTES`), one of an attachment up to 1 MiB (`agent_hub.crypto.attachment.CHUNK_BYTES`) and one of a run log up to 256 KiB (`agent_hub.crypto.runlog.CHUNK_BYTES`), each sealed with 28 B more, and the body of a `PUT` may be up to 4 MiB (`EVENT_BATCH_BYTES`).
  - Proposal: a chunk size at which the measure of section 2, receiving the body and sending the answer included, stays within 100 ms.
- The other routes whose request body may be up to 4 MiB (`max_body=EVENT_BATCH_BYTES`, `agent_hub.http.routing`; `event_batch_bytes` in `agent_hub.config`), against the default of 1 MiB.
  They are `POST /v1/events`, `POST /v1/device/outbox`, `POST /v1/orgs`, `POST /v1/orgs/{org}/log`, `POST /v1/wraps`, `POST /v1/device/pr-watch`, `POST /v1/device/renewal-handovers`, `POST /v1/device/platform-key/wraps` and `POST /v1/platform/key`.
  Likewise `POST /v1/me/agents`, `POST /v1/agent/identity`, `POST /v1/me/credentials/rotate`, `PUT /v1/personal-rules/{id}`, `PUT /v1/github-identities/{id}`, `PUT /v1/mailboxes/{id}`, `PUT /v1/subscriptions/{id}` and `PUT /v1/vault/items/{id}`.
  - Reason: a batch of events or log entries, wraps or sealed records of up to 4 MiB is received, checked and stored in one request.
  - Proposal: a body bound at which the measure of section 2, receiving the body and storing it included, stays within 100 ms, with larger batches split by the client.
- `PUT /v1/device/tasks/{task}/monitor/runs/{run}`.
  - Reason: the report of a monitor run may be about 1.85 MiB (`REPORT_BODY_MAX` in `agent_hub.monitor.routes`), above the default of 1 MiB.
  - Proposal: as for the other large bodies.
- `GET /v1/device/pull` and `GET /v1/scopes/{scope_id}/events`.
  - Reason: a page holds up to 4 MiB of stored event bytes (`agent_hub.events.read.PAGE_BYTES`, used by `agent_hub.device.pull`), below 6 MiB of JSON by the comment of that constant.
  - Proposal: a page bound in bytes at which the measure of section 2, sending the answer included, stays within 100 ms.
- `POST /v1/device/loki/query` (production logs, 03-api.md section 6.1, ADR-775).
  - Reason: the hub sends the query to the log store inside the request and waits up to 20 s for its answer (`agent_hub.loki.client.TIMEOUT_SECONDS`, applied in `agent_hub.loki.client.fetch`, which `agent_hub.loki.routes` calls); it reads up to 16 MiB of it (`agent_hub.loki.client.MAX_BODY_BYTES`).
    It is the only call to another system inside a request of the hub (the outbound clients found by a search for `httpx` in `src/agent_hub`: the other ones, web push and the GitHub App, run in a worker or a job).
  - Proposal: accept and return or a job (section 4) - the request records the query and answers at once, a job of the hub runs it, and the device fetches the result with calls that each answer within 100 ms.
  - Repair: #2868 builds the proposal on the owner's order of 2026-12-26 to repair the row of this call; the hub answers `pending` once the query is admitted and runs it after the request, for every device that announced `loki.pending`.
    The request of an older runner still waits for the log store, so the call stays open for it until no such runner is left.

This section lists the calls of these kinds that exist at the snapshot of section 6.
A call of one of these kinds that is found later or enters `develop` after the snapshot is reported for the owner's decision: the pull request that finds it adds a row of its own under rule E-87 to [part D of the concept file](../KONZEPT.md#d-offen), in the form of that list and closed by the owner's decision, and does not list the call here.
A pull request that adds a call of one of these kinds does not list it here either; only the owner decides an exemption for it, asked before the call is built.

### 6. A violation is a bug

A call or a statement over the bound is a bug.
It is repaired as a bug fix in a pull request of its own, with the figures before and after, measured as section 2 says.
It is never repaired behind a feature switch, and the repair never waits for another feature.
This section alone states which calls are open and what a pull request that touches a call must show; every other document refers to it.

Open calls are exactly the calls section 5 lists by name.
Sections 5 and 9 are a snapshot: they list what exists on `develop` at commit `fc514f6a84e08204ab09ad45e6d65669b2ae58dd`.
A call or a place that enters `develop` after that commit, or that is found later, is not listed by this decision: such a call has the full duty below, such a bound, wait, lock, timeout, alarm or test is no place and gives no call any room, and only a decision of the owner adds a call to section 5 or a place to section 9, never a pull request by its own listing.
Nothing else is an open call, also not a call that a place of section 9 names or that passes through such a place.

A pull request that touches an open call shows the call's figures before and after, must not make it slower, and repairs it, so that it holds the bound, where the pull request's topic is that call.
The property for which section 5 lists the call (its hold, its stream, its large transfer, its call to another system) is no defect of such a pull request whose topic is not that call; where its topic is that call, the repair above is required.
Everything the pull request itself adds to or changes in that call is judged like a change of any other call.
The recording that section 7 requires (the duration of every request and of every statement) is no slowdown in the sense of this section, by the owner's decision of 2026-12-15: the pull request that adds or changes the recording states its measured cost per request and per statement, and no call may break the bound because of it.

Every other call has the full duty: a pull request that adds or changes it, or a statement behind it, shows that it holds the bound at a volume like production's (the number of rows of the tables it reads, as production has them); a measurement on an empty or small database is no proof.
That includes a call that a place of section 9 names or that passes through one and that section 5 does not list by name.

A place of section 9 (a bound, wait, lock, timeout, alarm or test) is open as a place: it contradicts the rule until its repair is merged or the owner decides on it.
It gives no call any room.

### 7. What the rule requires of its enforcement

The rule requires the following; this decision states them as requirements, not as things that exist:

- The hub records the duration of every request, per route, as section 2 measures it, and the duration of every statement, without bodies, parameters or secrets.
- A metric of these durations and an alarm for every single request and every statement over the bound.
- A view for the operator of the routes and statements that broke the bound recently, with their figures.
- A test in CI that fails when a single request of a route, or a statement behind it, takes longer than 100 ms, measured as section 2 says, at a volume like production's.
  Under [ADR-3753](3753-software-tests-and-the-100-ms-measurement-are-separate.md) the separate measurement of the response times takes the place of this test, and the bound, the volume and the measure stay as they are.
- A statement timeout and pool settings that fit the rule: no statement runs longer than 100 ms, and no call waits for a connection so long that it cannot answer within 100 ms.
- A bound on every wait for a lock inside a request, also for the advisory locks the hub takes with `pg_advisory_xact_lock`: at the snapshot of section 6 no request path sets a `lock_timeout`, so such a wait has no bound (section 9).
- A bound on identical work that runs at the same time: the same expensive request of several callers does not run several times side by side.
- An inventory in the repository that lists every known violation with its route or statement, its figures and the pull request that repairs it, until it lists none.

### 8. Relation to the page budget

The rule "Every page within 100 ms" (`CONTRIBUTING.md`; 06-web.md section 12.2a) stays as it is.
Where it applies it is the stricter rule: a request a held page waits for answers within 50 ms at the hub.
This rule covers every call of the hub, also the calls no page waits for: the device API, the agent tool, the synchronization, the live channels and the operator's calls.

### 9. Texts that state otherwise at the snapshot

These texts, settings and tests of the snapshot of section 6 state a bound, wait, lock, timeout, alarm or test of the hub that does not fit the rule; each keeps its behaviour and is open as a place (section 6) until the owner decides or its repair is merged.

Texts:

- [03-api.md section 4.6](../spec/03-api.md#46-tasks-and-sessions) and [ADR-906](906-work-management.md) §6: a statement of a task query may take 10 s, and a request may take a multiple of that.
- [03-api.md section 4.1](../spec/03-api.md#41-configuration-and-identity) `POST /v1/me/host/poll`: the long poll of the laptop bridge, held up to 20 s; [11-agent-access.md](../spec/11-agent-access.md) (`host on`) describes the same long poll.
- [03-api.md section 6.1](../spec/03-api.md#61-endpoints) `POST /v1/device/host/request`: the device's request, held up to 20 s; [ADR-904](904-hosted-session-with-the-owners-full-capabilities.md) (stage S4a) describes both holds.
- [03-api.md section 6.1](../spec/03-api.md#61-endpoints) `POST /v1/device/loki/query`: the hub sends the query to the log store inside the request and answers with its result ([ADR-775](775-production-logs-through-the-hub.md)); the request to the log store may take 20 s (`agent_hub.loki.client.TIMEOUT_SECONDS`).
- [03-api.md section 5](../spec/03-api.md#5-browser-live-channel), [01-requirements.md](../spec/01-requirements.md) and [09-milestones.md](../spec/09-milestones.md): an event reaches the browser's live channel within 300 ms at the 95th percentile.
- [07-testing.md](../spec/07-testing.md) PERF-03 (and PERF-05, which holds PERF-03), restated by [ADR-048](048-outbox-push-pacing-start-to-start.md) and [ADR-050](050-hedged-outbox-push.md): runner outbox write to browser frame within 300 ms at the 95th percentile, a chain that holds the outbox push and the live channel of the hub.
  ADR-048 also chooses its push interval by keeping PERF-03 at the 95th percentile at or below 240 ms.
- [05-runner.md section 7](../spec/05-runner.md#7-terminal-recording-adr-016): pane to browser within 1 s at the 95th percentile, a chain that holds the same calls of the hub.
- [ADR-106](106-vnc-when-a-human-is-needed.md) ("pairs them (at most 120 s)") and [05-runner.md](../spec/05-runner.md) sections 11.3a and 11.3b (`unpaired` after 120 s): the terminal and remote screen channels wait up to 120 s for their other end (`agent_hub.vnc.relay.PAIR_SECONDS`).
- [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) (status Proposed, built as `agent_hub.pulls`): its summary states an answer within 100 ms at the 95th percentile, and its section 7 a test of the 95th percentile below 100 ms and an alert at the 95th percentile for its routes; both exist (the two tests below and the next entry).
- [08-monitoring.md](../spec/08-monitoring.md) `agent-hub-pulls-read-slow` (its rule in `deploy/monitoring/alerting/agent-platform.yaml`): it alerts only when the 95th percentile of one of the four read routes of the core pull requests stays above 100 ms for 10 minutes, measured by the histogram `agent_hub_pulls_read_seconds`, which takes less than section 2 measures (Context).
- [07-testing.md](../spec/07-testing.md) PERF-06: the hub's health may take 1 s at the 95th percentile.
- [The runbook of the hub's storage](../runbooks/hub-storage.md) (`agent-hub storage-cleanup`, `agent_hub.storage.classes`, a manual step of the operator): a batch that lifts the refuse-change trigger of an archive table or of `hub.row_history` holds a SHARE ROW EXCLUSIVE lock on that table until its commit.
  Meanwhile the hub's own moves into that archive and every kept update of a table with a `hub.keep_row()` trigger wait for it.
  The runbook states the measured wait of such a writer: 18 ms on average, 104 ms at the 99th percentile, at most 1.3 s; the cleanup's own bound of 2 s (`DEFAULT_LOCK_TIMEOUT_MS`) bounds only its wait for the lock, not the wait of the hub's writers.
- [The runbook of the hub's storage](../runbooks/hub-storage.md) section 4 (`agent-hub storage-reclaim`, `agent_hub.storage.reclaim`, a manual step of the operator while the hub runs): without `--plain` it runs `VACUUM (FULL, ANALYZE)` and holds an ACCESS EXCLUSIVE lock on one table while it copies it, about a minute per GB left.
  Meanwhile every reader and writer of that table waits, each holding a connection of the hub's pool.
  The runbook states that a table of a few GB pauses the hub for minutes, that the copy of `context_chunk` takes 40 minutes or more and its waiting requests can use up the pool and stall the whole hub, and that the copy of `row_history` or `context_chunk_removed` blocks the hub's writes to it.
  Its own bound of 5 s (`DEFAULT_LOCK_TIMEOUT_MS`) bounds only its wait for the lock, during which the requests to that table that come after it wait behind it, not the wait of the hub's requests during the copy.
  For `event` the same section names `agent-hub storage-swap`, which copies without a lock and holds one only for the exchange; it gives up a lock it does not get within 150 ms, and every statement after it gets only what is left of 300 ms for the whole attempt.
  Its copy competes for the disk: written without a limit it saturated it, and single appends of the trial waited seconds for their own write into the server's log.
  So it writes at most 16 MB per second and rests in between (`DEFAULT_MEGABYTES_PER_SECOND`).
  In the trial on 12 GB 3 of 124,391 appends took more than 500 ms, the slowest 656 ms, each while the disk itself stalled for 573 to 612 ms; without the copy the slowest append took 294 ms.
- [The runbook of export and restore](../runbooks/export-restore.md) section 4 (`agent-hub rebuild-projections`, `agent_hub.backup.rebuild`, a manual step of the operator while the hub runs): also with `--check`, its one transaction takes an EXCLUSIVE lock on every table that is not append-only (rebuild.py:118) for the whole rebuild and both digests.
  Meanwhile every request that writes to one of these tables waits until the transaction ends, without a bound; plain reads continue, a locking read (`FOR SHARE`/`FOR UPDATE`) waits too.
  Its own bound of 30 s (`LOCK_TIMEOUT_MS`) bounds only its wait for the locks, during which the writers that come after it wait behind it, not the wait of the hub's requests during the rebuild.

`agent-hub migrate` and `agent-hub restore`, which take table locks as well (the statements of each migration, an ACCESS EXCLUSIVE lock on every hub table for the restore), run while the hub is stopped ([platform-release.md](../runbooks/platform-release.md) steps 4 and 5, [export-restore.md](../runbooks/export-restore.md) section 3), so no request waits for them and they are no place.

Settings of the hub without a text of the specification:

- The pool of the hub process: a request waits up to 30 s for a connection (`agent_hub.app.POOL_OPEN_TIMEOUT_SECONDS`, passed to `agent_hub.db.pool.open_pool`).
- The read log: a repeated read waits up to 30 s until the first row of its key is stored (`agent_hub.http.readlog.FIRST_WAIT_SECONDS`).
- `GET /v1/health` waits up to 2 s for a connection (`agent_hub.health.routes.PROBE_TIMEOUT_SECONDS`).
- Advisory locks: the hub takes transaction-level advisory locks (`pg_advisory_xact_lock`) at 55 places of the Python code of `src/agent_hub` and in two triggers of migration `20261212172315_issue_types`.
  No request path sets a `lock_timeout` (it is set only by backup, restore, migration, storage reclaim and storage cleanup), so a request waits without a bound for such a lock and for every row lock (`SELECT ... FOR UPDATE`/`FOR SHARE` without `NOWAIT` or `SKIP LOCKED`, a conflicting `UPDATE` or `DELETE`); only the statements of a task query end at their statement timeout of 10 s.
  The audit lock `AUDIT_LOCK` is taken by `agent_hub.audit.chain.append_audit` (chain.py:276), which the write audit and the first read of every read-log key run, so every request may wait for it; it is also taken at attention/store.py:253 and :338, automerge/store.py:769, capacity/marks.py:331, capacity/rebalance.py:106, capacity/stuck.py:273, contexts/watch.py:880 and :1112.
  Further `AUDIT_LOCK` places: failover/sweep.py:306 and :347, failover/watchdog.py:184, handling/settings.py:106, milestones/service.py:673 and :738, models/access.py:744, operations/jobs.py:73, operations/register.py:937, sessions/overflow.py:124, whiteboards/projection.py:134.
  The other locks, each a global key or a key per organization, workgroup, task, user or subject: `ACCESS_LOCK` models/access.py:745; `PAIRING_LOCK` agents/store.py:213 and :373; `ATTACHMENT_LOCK` attachments/store.py:98; `EVENT_BATCH_LOCK` audit/eventbatch.py:77; `CHECKPOINT_LOCK` audit/jobs.py:33; `MIGRATE_LOCK` backup/restore.py:869 and db/migrate.py:300.
  Also `hub.fx_rate` billing/fx.py:111, `hub.price_list` billing/prices.py:375, `hub.market_price` consumption/prices.py:140, `EPOCH_LOCK` community/distribution.py:76, `MESSAGE_LOCK` community/store.py:339, `CONTEXT_LOCK` and `COMMIT_LOCK` contexts/store.py:336 and :447, `PROMPT_LOCK` contexts/watch.py:873, tasks/queue.py:230 and tasks/service.py:780.
  Also, since #5737, `ACCESS_LOCK` for the program choice of a task creation (agents/choice.py, `_in_turn`), after the audit lock; it replaces the lock of its own (`CHOICE_LOCK`) of #3712.
  Also `TASK_CREATE_LOCK` events/store.py:298, the CI check key events/store.py:410, `hub.host.<id>` hostbridge/service.py:213, `hub.loki.query` loki/service.py:60, `PLATFORM_LOG_LOCK` platform/log.py:221, the sync key pulls/sync.py:136, `hub.repo_watch` repos/store.py:194, `OWNER_LOCK` sessions/model_retry.py:56 and the day key telemetry/store.py:77.
  Also `vault_send:<subject>` vault/hold.py:94, `vault:<scope>` vault/store.py:461, `hub.github_delivery` and `hub.github_hook` webhooks/store.py:46 and :74, `CONFIG_LOCK` workflows/store.py:150 and workitems/store.py:153, `TREE_LOCK` workitems/store.py:502 and `KEY_LOCK` workitems/store.py:507.
  A lock taken only by a job still makes a request that takes the same lock wait (section 3).
  The places are given as file and line of `src/agent_hub`, as the repository's documents cite code elsewhere; they hold at the snapshot of section 6, whose `src/` this pull request carries unchanged, and the lock keys and modules stay the way to find them when lines move.

Tests that hold a hub route, or the work behind it, to a bound that does not fit the rule; the Python tests are marked `timing`, and the end-to-end specs of `e2e/platform/perf` are Playwright specs:

- `tests/platform/hub/tasks/test_query_cost.py` held a request of the worst task-query trees to 5 s until ADR-3753; since then it judges no time.
- `tests/platform/hub/contexts/test_pr_who_timing.py` and `tests/platform/hub/contexts/test_pr_who.py`: `GET /v1/me/pr-involvement` within 100 ms at the 95th percentile and at the median (`BOUND_S`), not for every request.
- `tests/platform/hub/mainagents/test_volume.py`: `GET /v1/orgs/{org}/people/agents` and `GET /v1/orgs/{org}/main-agents` within 5 s (`PAGE_SECONDS`).
- `tests/platform/hub/starts/test_volume.py`: `GET /v1/orgs/{org}/session-starts` within 5 s (`SECONDS`).
- `tests/platform/hub/pulls/routes/test_pulls_read_timing.py`: the four read routes of the core pull requests within 100 ms at the 95th percentile of 200 signed requests each (`P95_SECONDS`), not for every request.
- `tests/platform/hub/pulls/test_pulls_read_timing.py`: the read behind each of these routes (`agent_hub.pulls.read`) within 100 ms at the 95th percentile of 200 calls each (`P95_SECONDS`), not for every request.
- `tests/platform/hub/models/test_subscription_summary_rules.py`: the computation of `GET /v1/me/subscriptions/summary` (`agent_hub.subscriptions.summary`) within 0.5 s, 2 s and 2.5 s.
- `tests/platform/hub/stream/test_latency.py` (not marked `timing`) held an event from the hub's receive to the browser's frame to 300 ms at the 95th percentile until ADR-3753; since then it only prints the latency and judges no bound.
- `tests/platform/hub/stream/test_terminal_e2e.py` held the median time from a key to its echo through the hub's terminal WebSocket `/v1/sessions/{session}/terminal/{request}` below 1000 ms until ADR-3753; since then it only prints that time and judges no bound.
- `e2e/platform/perf/perf-03-event-latency.spec.ts` (PERF-03) with `e2e/platform/orchestrator/routes/latency.py:38`: runner outbox write to browser frame within 300 ms at the 95th percentile (`EVENT_LIMIT_MS`), a chain through the outbox push and the live channel of the hub.
- `e2e/platform/perf/perf-03-reconnect-latency.spec.ts:26`: the catch-up of a turn's backlog after a reconnect ("a few seconds of pushes and one gap pull" by the spec's comment) within 5 s (`CATCH_UP_LIMIT_MS`), a chain of hub calls; its reconnect wait (`RECONNECT_LIMIT_MS`, line 24) is the clients' backoff before any call and bounds no call.
- `e2e/platform/perf/perf-05-parallel-vms.spec.ts:45`: `GET /v1/health` within 1 s at the 95th percentile and at its maximum while 30 sessions start (`HUB_PROBE_LIMIT_MS`).
- `e2e/platform/perf/perf-06-device-capacity.spec.ts:48`: `GET /v1/health` within 1 s at the 95th percentile while a step of sessions starts (`hub_p95_ms`).
- `web/e2e/volume/page-budget.ts` (the page budget): it reads the hub's time from `Server-Timing`, which ends at the start of the response, and scales its 50 ms by the calibrated slowdown of the test device; it is no proof that a call holds this rule, and the page budget itself stays as it is (section 8).

## Consequences

- `CONTRIBUTING.md` states the rule in its section "Every hub call within 100 ms", and every review asks for it (`REVIEW.md`, section "Every hub call within 100 ms (E-87)").
- A route or statement that is slow at the snapshot is no permission: it is a bug until it is repaired.
- The calls section 5 lists stay open in part D until the owner decides; nobody else grants an exemption, also not in a pull request, a runbook or a test.
- Which calls are open and what a pull request that touches a call must show is stated in section 6.
