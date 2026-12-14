# ADR-1191: Every API call of the hub answers within 100 ms

Status: Accepted (2026-12-14; rule of the owner).
Supersedes nothing; the page budget of [06-web.md section 12.2a](../spec/06-web.md#122a-page-budget-100-ms) stays as it is and is the stricter bound where it applies.

- [KONZEPT](../KONZEPT.md): [E-87](../KONZEPT.md#e-87), [E-19](../KONZEPT.md#e-19), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: No API call of the hub may take longer than 100 ms from the moment the hub received the request to the moment it handed the last byte of its answer to the transport, for every single request of every route.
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

What exists at the time of this decision and bears on the rule:

- The pool of the hub process, opened by `agent_hub.app` with `agent_hub.db.pool.open_pool`: 10 connections (the default `max_size` of `open_pool`) and 30 s of waiting for one (`agent_hub.app.POOL_OPEN_TIMEOUT_SECONDS`, passed to `open_pool` as `timeout`, which is the pool's wait for a connection as well as the wait of its opening).
- The hub's own time of an API answer in the header `Server-Timing: hub;dur=<ms>` (`agent_hub.http.headers`): it is taken when the response starts, before the body is sent.
- The page budget (`CONTRIBUTING.md`, "Every page within 100 ms"; 06-web.md section 12.2a): a held page shows its content within 100 ms, and every request it waits for answers within 50 ms at the hub, checked by the volume gate for the pages of `HELD`.
- A statement timeout of 10 s for the task queries with `query`, `tz` or `group` (`agent_hub.tasks.query.STATEMENT_TIMEOUT_MS`, [03-api.md section 4.6](../spec/03-api.md#46-tasks-and-sessions), [ADR-906](906-work-management.md) §6).
- Tests marked `timing` that hold single routes or the work behind them to time bounds, most of them longer than 100 ms or taken as a percentile; section 9 lists them.
- No other statement timeout of a request, and no metric or alarm of the duration of a hub request.

## Decision

### 1. The rule

Every API call of the hub answers within 100 ms.
Rule [E-87](../KONZEPT.md#e-87) holds it in the owner's words.
The rule says "never": one request over 100 ms breaks it.

### 2. What is measured

The measure is the time at the hub from the moment the request was received to the moment the last byte of the answer was handed to the transport.
It is taken per route and for every single request.
The time of the network before and after the hub does not count; everything inside the hub counts: authentication, the read log and the write audit, waiting for a database connection, every statement, every call to another system and the sending of the body.
A median, a 95th or a 99th percentile is only an aid for reports, never the bound.
The header `Server-Timing` ends at the start of the response, so it is narrower than this measure and does not show that a call holds the rule.

### 3. Scope

The rule covers every route of the hub: the browser API, the device API, the routes the agent tool calls, the synchronization of the devices (outbox, pull, device state), the live channels and every other route under `/v1/` and outside it.
It also covers every database statement behind these routes.
A statement that alone needs longer than 100 ms breaks the rule, also when the route answers in time by chance.
Jobs of the hub that run outside a request are no calls, but they must not hold a connection, a lock or another resource a call needs so long that the call waits beyond the bound.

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
- Dropping data to be faster: deleting or no longer storing what the hub receives is forbidden by rule [E-66](../KONZEPT.md#e-66) ("The hub does not delete").
- Cutting what an answer contains below what the caller needs, so that a second call or a client computation has to make up for it.

### 5. Calls whose nature does not fit a 100 ms answer

Some calls do not end with one answer by their nature: a live channel that stays open, a long poll that waits on purpose, a large upload or download.
Only the owner decides an exemption for such a call.
No exemption is granted by this decision.
Until the owner decides, each such call is open, with its reason and a proposal, in [part D of the concept file](../KONZEPT.md#d-offen) under rule E-87.
The calls known at the time of this decision:

- `GET /v1/stream` (the browser live channel, server-sent events, 03-api.md section 5).
  - Reason: it stays open and sends frames as events arrive; a heartbeat every 15 s.
  - Proposal: the opening (time to the start of the response) and the preparation of every frame each within 100 ms; the time the channel stays open is no answer time.
- `GET /v1/device/ws` (the device WebSocket, 03-api.md section 6.2), the terminal channels `/v1/sessions/{session}/terminal/{request}` and `/v1/device/terminal/{request}` and the remote screen channels `/v1/vnc/{request}` and `/v1/device/vnc/{request}`.
  - Reason: WebSockets that stay open while the device or the person is connected.
  - Proposal: the upgrade answered and every received message handled within 100 ms.
- `POST /v1/me/host/poll` (the laptop bridge, 03-api.md section 4.1).
  - Reason: a long poll held up to 20 s (`agent_hub.hostbridge.routes.HOLD`) until a request of the user waits.
  - Proposal: a hint over an open channel instead of the held answer, or the hold counted as waiting and the work around it within 100 ms.
- `POST /v1/device/host/request` (the device's request of a host operation, 03-api.md section 6.1).
  - Reason: after the admission the hub holds the request up to 20 s (`agent_hub.hostbridge.routes.HOLD`, a look at the stored state every 0.5 s) until the bridge answered, and answers `pending` after that, so the device asks again.
  - Proposal: accept and return - the admission answers at once with `pending`, and the device asks for the outcome with calls that each answer within 100 ms, or the outcome reaches the device over its WebSocket.
- `GET /downloads/runner/{name}` for the runner package.
  - Reason: the whole package in one answer.
  - Proposal: the start of the response within 100 ms, the transfer bounded by its size and the network.
- The chunked transfers: `PUT` and `GET` of `/v1/device/contexts/{object}/chunks/{index}`, the attachment chunks of the browser and of the devices, `GET /v1/tasks/{task}/logs/{object}/chunks/{index}`, and the outbox push `POST /v1/device/outbox`.
  - Reason: a chunk holds up to 2 MiB and 28 B, and a body may be up to 4 MiB.
  - Proposal: a chunk size at which the hub's whole time, the body included, stays within 100 ms.

A call found later that belongs to this kind is added to the same place, as open, in the pull request that finds it.

### 6. A violation is a bug

A call or a statement over the bound is a bug.
It is repaired as a bug fix in a pull request of its own, with the figures before and after, measured as section 2 says.
It is never repaired behind a feature switch, and the repair never waits for another feature.
A pull request that adds or changes a route or a statement shows that the call holds the bound at a volume like production's (the number of rows of the tables it reads, as production has them); a measurement on an empty or small database is no proof.

### 7. What the rule requires of its enforcement

The rule requires the following; this decision states them as requirements, not as things that exist:

- The hub records the duration of every request, per route, as section 2 measures it, and the duration of every statement, without bodies, parameters or secrets.
- A metric of these durations and an alarm for every answer over the bound.
- A view for the operator of the routes and statements that broke the bound recently, with their figures.
- A test in CI that fails when a route exceeds its budget at the test volume.
- A statement timeout and pool settings that fit the rule: no statement may hold a connection for seconds, and no call may wait 30 s for a connection.
- A bound on identical work that runs at the same time: the same expensive request of several callers does not run several times side by side.
- An inventory in the repository that lists every known violation with its route or statement, its figures and the pull request that repairs it, until it lists none.

### 8. Relation to the page budget

The rule "Every page within 100 ms" (`CONTRIBUTING.md`; 06-web.md section 12.2a) stays as it is.
Where it applies it is the stricter rule: a request a held page waits for answers within 50 ms at the hub.
This rule covers every call of the hub, also the calls no page waits for: the device API, the agent tool, the synchronization, the live channels and the operator's calls.

### 9. Texts that state otherwise today

These texts, settings and tests state a bound, a wait or a timeout of the hub that does not fit the rule; each keeps its behaviour and is open under the rule until the owner decides or the repair is merged.

Texts:

- [03-api.md section 4.6](../spec/03-api.md#46-tasks-and-sessions) and [ADR-906](906-work-management.md) §6: a statement of a task query may take 10 s, and a request may take a multiple of that.
- [03-api.md section 4.1](../spec/03-api.md#41-configuration-and-identity) `POST /v1/me/host/poll`: the long poll of the laptop bridge, held up to 20 s.
- [03-api.md section 6.1](../spec/03-api.md#61-endpoints) `POST /v1/device/host/request`: the device's request, held up to 20 s.
- [03-api.md section 6.1](../spec/03-api.md#61-endpoints) `POST /v1/device/loki/query`: the hub sends the query to the log store inside the request and answers with its result ([ADR-775](775-production-logs-through-the-hub.md)); the request to the log store may take 20 s (`agent_hub.loki.client.TIMEOUT_SECONDS`).
- [03-api.md section 5](../spec/03-api.md#5-browser-live-channel), [01-requirements.md](../spec/01-requirements.md) and [09-milestones.md](../spec/09-milestones.md): an event reaches the browser's live channel within 300 ms at the 95th percentile.
- [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md): the routes of the pull requests of the core repositories answer within 100 ms at the 95th percentile, tested and alerted as a percentile.
- [07-testing.md](../spec/07-testing.md) PERF-06: the hub's health may take 1 s at the 95th percentile.

Settings of the hub without a text of the specification:

- The pool of the hub process: a request waits up to 30 s for a connection (`agent_hub.app.POOL_OPEN_TIMEOUT_SECONDS`, passed to `agent_hub.db.pool.open_pool`).
- The read log: a repeated read waits up to 30 s until the first row of its key is stored (`agent_hub.http.readlog.FIRST_WAIT_SECONDS`).
- `GET /v1/health` waits up to 2 s for a connection (`agent_hub.health.routes.PROBE_TIMEOUT_SECONDS`).

Tests that hold a hub route, or the work behind it, to a bound that does not fit the rule (all marked `timing`):

- `tests/platform/hub/tasks/test_query_cost.py`: a request of the worst task-query trees within 5 s (`BUDGET`).
- `tests/platform/hub/contexts/test_pr_links_timing.py`: `GET /v1/workgroups/{wg}/pr-links` within 100 ms at the 95th percentile (`BUDGET_MS`), not for every request.
- `tests/platform/hub/contexts/test_pr_who_timing.py` and `tests/platform/hub/contexts/test_pr_who.py`: `GET /v1/me/pr-involvement` within 100 ms at the 95th percentile and at the median (`BOUND_S`), not for every request.
- `tests/platform/hub/attention/test_volume.py`: every page of `GET /v1/orgs/{org}/attention` within 5 s (`PAGE_SECONDS`).
- `tests/platform/hub/mainagents/test_volume.py`: `GET /v1/orgs/{org}/people/agents` and `GET /v1/orgs/{org}/main-agents` within 5 s (`PAGE_SECONDS`).
- `tests/platform/hub/starts/test_volume.py`: `GET /v1/orgs/{org}/session-starts` within 5 s (`SECONDS`).
- `tests/platform/hub/models/test_subscription_summary_rules.py`: the computation of `GET /v1/me/subscriptions/summary` (`agent_hub.subscriptions.summary`) within 0.5 s, 2 s and 2.5 s.
- `tests/platform/hub/stream/test_latency.py`: an event from the hub's receive to the browser's frame within 300 ms at the 95th percentile (`P95_LIMIT_SECONDS`).

## Consequences

- `CONTRIBUTING.md` states the rule in its section "Every hub call within 100 ms", and every review asks for it (`REVIEW.md`, section "Every hub call within 100 ms (E-87)").
- A route or statement that is slow today is no permission: it is a bug until it is repaired.
- A call whose nature does not fit stays open in part D until the owner decides; nobody else grants an exemption, also not in a pull request, a runbook or a test.
