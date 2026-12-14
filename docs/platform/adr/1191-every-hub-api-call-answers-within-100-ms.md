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
- Tests, most of them marked `timing`, that hold single routes or the work behind them to time bounds, most of them longer than 100 ms or taken as a percentile; section 9 lists them.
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

Some calls do not end with one answer within 100 ms by their nature or by their present design: a live channel that stays open, a long poll or a held request that waits on purpose, a large upload or download, and a call to another system inside the request.
Only the owner decides an exemption for such a call; for a call to another system the way of section 4 (accept and return, or a job) is the proposal, and nothing here implies an exemption.
No exemption is granted by this decision.
Until the owner decides, each such call is open, with its reason and a proposal, in [part D of the concept file](../KONZEPT.md#d-offen) under rule E-87.
The list is derived from the code with the searches named in the pull request that wrote it (routes with a body limit above the default of 1 MiB, answers bounded in MiB or not bounded, holds and waits, outbound clients).
The calls known at the time of this decision:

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
- `GET /downloads/runner/{name}` for the runner package.
  - Reason: the whole package in one answer.
  - Proposal: the start of the response within 100 ms, the transfer bounded by its size and the network.
- The chunked transfers: `PUT` and `GET` of `/v1/device/contexts/{object}/chunks/{index}`, `PUT` and `GET` of `/v1/workgroups/{wg}/attachments/{object}/chunks/{index}`, `GET /v1/device/attachments/{object}/chunks/{index}` and `GET /v1/tasks/{task}/logs/{object}/chunks/{index}`.
  - Reason: a chunk of a context holds up to 2 MiB of plaintext (`agent_hub.crypto.context.CHUNK_BYTES`), one of an attachment up to 1 MiB (`agent_hub.crypto.attachment.CHUNK_BYTES`) and one of a run log up to 256 KiB (`agent_hub.crypto.runlog.CHUNK_BYTES`), each sealed with 28 B more, and the body of a `PUT` may be up to 4 MiB (`EVENT_BATCH_BYTES`).
  - Proposal: a chunk size at which the hub's whole time, the body included, stays within 100 ms.
- The other routes whose request body may be up to 4 MiB (`max_body=EVENT_BATCH_BYTES`, `agent_hub.http.routing`; `event_batch_bytes` in `agent_hub.config`), against the default of 1 MiB.
  They are `POST /v1/events`, `POST /v1/device/outbox`, `POST /v1/orgs`, `POST /v1/orgs/{org}/log`, `POST /v1/wraps`, `POST /v1/device/pr-watch`, `POST /v1/device/renewal-handovers`, `POST /v1/device/platform-key/wraps` and `POST /v1/platform/key`.
  Likewise `POST /v1/me/agents`, `POST /v1/agent/identity`, `POST /v1/me/credentials/rotate`, `PUT /v1/personal-rules/{id}`, `PUT /v1/github-identities/{id}`, `PUT /v1/mailboxes/{id}`, `PUT /v1/subscriptions/{id}` and `PUT /v1/vault/items/{id}`.
  - Reason: a batch of events or log entries, wraps or sealed records of up to 4 MiB is received, checked and stored in one request.
  - Proposal: a body bound at which the hub's whole time, receiving and storing included, stays within 100 ms, with larger batches split by the client.
- `PUT /v1/device/tasks/{task}/monitor/runs/{run}`.
  - Reason: the report of a monitor run may be about 1.85 MiB (`REPORT_BODY_MAX` in `agent_hub.monitor.routes`), above the default of 1 MiB.
  - Proposal: as for the other large bodies.
- `GET /v1/device/pull` and `GET /v1/scopes/{scope_id}/events`.
  - Reason: a page holds up to 4 MiB of stored event bytes (`agent_hub.events.read.PAGE_BYTES`, used by `agent_hub.device.pull`), below 6 MiB of JSON by the comment of that constant.
  - Proposal: a page bound in bytes at which the hub's whole time, the body included, stays within 100 ms.
- `GET /v1/wraps`, `GET /v1/orgs/{org}/catch-up`, `GET /v1/device/wraps` and the membership of `GET /v1/orgs/{org}`.
  - Reason: key material and the membership answer complete, without a page bound, by design (03-api.md section 1, "Pagination").
  - Proposal: pages that each answer within 100 ms, or a bound that keeps the complete answer within 100 ms.
- The answers that may hold 1 000 entries or more in one answer, up to a cap; derived from search E of the pull request that wrote this list (every cap constant of 1 000 or more in `src/agent_hub`, every use of `paging.CAP_*`, every SQL `LIMIT` of 1 000 or more), each hit checked for a route that answers that many entries at once.
  Without paging (03-api.md section 1, "Pagination"): `GET /v1/whiteboards/{entry}/history` (10 000 events, `agent_hub.whiteboards.read.HISTORY_MAX`), `GET /v1/orgs/{org}/devices` and `GET /v1/workgroups/{wg}/device-candidates` (10 000 by 03-api.md; for the candidates `agent_hub.workgroups.read.DEVICES_MAX`), `GET /v1/monitoring/overview` (2 000 sessions, `agent_hub.monitoring.read.SESSIONS_MAX`).
  Likewise `GET /v1/platform/enrollments` (10 000 log entries unpaged, `paging.CAP_LARGE` in `agent_hub.platform.routes`; 1 000 enrollments, `agent_hub.platform.enrollments.MAX_ENROLLMENTS`), `GET /v1/orgs/{org}/invites` and `GET /v1/platform/invites` (1 000, `MAX_LISTED`).
  Likewise `GET /v1/tasks/{task}/charges` (10 000 sessions, `agent_hub.billing.routes.SESSIONS`), `GET /v1/platform/fleet` (10 000 devices, 10 000 VMs, 30 000 organizations, `agent_hub.platform.fleet`), `GET /v1/tasks/{task}/queue` (10 000 prompts, `agent_hub.tasks.queue.QUEUE_MAX`), `GET /v1/platform/waiting` (10 000 workgroups, `agent_hub.scheduler.waiting.WAITING_MAX`).
  Likewise `GET /v1/platform/ui-health` (10 000 rows, `agent_hub.telemetry.store.ROWS_MAX`), `GET /v1/me` (up to 10 000 holders of the caller's credentials, `agent_hub.me.routes.MAX_HOLDERS`), `GET /v1/orgs/{org}/costs` (10 000 people with `people=all`, 1 000 tasks with `tasks=all`, 1 000 models, `agent_hub.costs.read`).
  Likewise `GET /v1/tasks/{task}/consumption` (1 000 sessions and 1 000 work VMs, `agent_hub.consumption.read.ROWS_MAX`, each session with up to 1 000 served entries, `agent_hub.subscriptions.sessions.SERVED_MAX`), `GET /v1/orgs/{org}/session-starts` (5 000 sessions, `agent_hub.sessions.starts.SESSIONS_MAX`).
  Likewise `GET /v1/sessions/{session}` (1 000 transitions and 1 000 children, `agent_hub.tasks.read`), `GET /v1/support/releases` (1 000, `RELEASES_MAX`), `GET /v1/me/invitees` (1 000, `agent_hub.users.identity.MAX_INVITEES`), `GET /v1/tasks/{task}/links` (1 000, `agent_hub.tasks.links.LIST_MAX`).
  Likewise `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}` (1 000 rows, `agent_hub.contexts.involvement.INVOLVED_MAX`), `GET /v1/orgs/{org}/repo-overview` with its change feed (1 000, `agent_hub.repos.store.CHANGES_MAX`), `GET /v1/device/state` (1 000 undelivered pings and 1 000 requested VM switches, `agent_hub.notifications.pings.STATE_LIMIT`, `agent_hub.vmswitch.service.REQUESTED_MAX`).
  Likewise the series of `GET /v1/monitoring/series` (20 000 points, `agent_hub.monitoring.read.MAX_POINTS`) and of the workgroup reads of `agent_hub.analysis.reads` (1 000 points, `MAX_POINTS`).
  Paged, with a page of up to 1 000 entries: `GET /v1/scopes/{scope_id}/events` (`agent_hub.events.read.PAGE_MAX`) and `GET /v1/device/pull` (`agent_hub.device.pull.PAGE_MAX`, and up to 10 000 cursors in one request, `agent_hub.device.routes.MAX_CURSORS`).
  Likewise `GET /v1/device/logs` (`agent_hub.device.logs.PAGE_MAX`), `GET /v1/orgs/{org}/log` (`LOG_PAGE_MAX`), `GET /v1/workgroups/{wg}/pr-links` (`agent_hub.contexts.routes.LIST_MAX`).
  - Reason: an answer of that many entries can exceed the bound at production volume.
  - Proposal: paging with a page size at which every answer stays within 100 ms, or a cap at which the answer stays within 100 ms.
- The requests that write up to 2 000 rows at once.
  A change of the work configuration that moves tasks (a workflow that archives a status, or a topic that gets another workflow) moves up to 2 000 tasks inside the request (`agent_hub.workflows.store.MOVE_MAX`; the job `workflows.moves` moves the rest).
  `POST /v1/orgs/{org}/topics/{topic}/keys/start` takes up to 2 000 items (`agent_hub.workitems.store.START_ITEMS_MAX`).
  - Reason: that many rows written in one request can exceed the bound.
  - Proposal: the request moves or writes no more than fits the bound and leaves the rest to the job that exists for it.
- `POST /v1/device/loki/query` (production logs, 03-api.md section 6.1, ADR-775).
  - Reason: the hub sends the query to the log store inside the request and waits up to 20 s for its answer (`agent_hub.loki.client.TIMEOUT_SECONDS`, used in `agent_hub.loki.routes`); it reads up to 16 MiB of it (`agent_hub.loki.client.MAX_BODY_BYTES`).
    It is the only call to another system inside a request of the hub (search B4 of the pull request: the other outbound clients, web push and the GitHub App, run in a worker or a job).
  - Proposal: accept and return or a job (section 4) - the request records the query and answers at once, a job of the hub runs it, and the device fetches the result with calls that each answer within 100 ms.

A call found later that belongs to this kind is added to the same place, as open, in the pull request that finds it.

### 6. A violation is a bug

A call or a statement over the bound is a bug.
It is repaired as a bug fix in a pull request of its own, with the figures before and after, measured as section 2 says.
It is never repaired behind a feature switch, and the repair never waits for another feature.
A pull request that adds or changes a route or a statement shows that the call holds the bound at a volume like production's (the number of rows of the tables it reads, as production has them); a measurement on an empty or small database is no proof.
A call that section 5 or section 9 lists as open has no more room than any other: a pull request that touches it shows its figures before and after, must not make it slower, and repairs it where the pull request's topic is that call.

### 7. What the rule requires of its enforcement

The rule requires the following; this decision states them as requirements, not as things that exist:

- The hub records the duration of every request, per route, as section 2 measures it, and the duration of every statement, without bodies, parameters or secrets.
- A metric of these durations and an alarm for every answer over the bound.
- A view for the operator of the routes and statements that broke the bound recently, with their figures.
- A test in CI that fails when a route exceeds its budget at the test volume.
- A statement timeout and pool settings that fit the rule: no statement may hold a connection for seconds, and no call may wait 30 s for a connection.
- A bound on every wait for a lock inside a request, also for the advisory locks the hub takes with `pg_advisory_xact_lock`: no request path sets a `lock_timeout` today, so such a wait has no bound (section 9).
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
- [03-api.md section 4.1](../spec/03-api.md#41-configuration-and-identity) `POST /v1/me/host/poll`: the long poll of the laptop bridge, held up to 20 s; [11-agent-access.md](../spec/11-agent-access.md) (`host on`) describes the same long poll.
- [03-api.md section 6.1](../spec/03-api.md#61-endpoints) `POST /v1/device/host/request`: the device's request, held up to 20 s.
- [03-api.md section 6.1](../spec/03-api.md#61-endpoints) `POST /v1/device/loki/query`: the hub sends the query to the log store inside the request and answers with its result ([ADR-775](775-production-logs-through-the-hub.md)); the request to the log store may take 20 s (`agent_hub.loki.client.TIMEOUT_SECONDS`).
- [03-api.md section 5](../spec/03-api.md#5-browser-live-channel), [01-requirements.md](../spec/01-requirements.md) and [09-milestones.md](../spec/09-milestones.md): an event reaches the browser's live channel within 300 ms at the 95th percentile.
- [07-testing.md](../spec/07-testing.md) PERF-03 (and PERF-05, which holds PERF-03), restated by [ADR-048](048-outbox-push-pacing-start-to-start.md) and [ADR-050](050-hedged-outbox-push.md): runner outbox write to browser frame within 300 ms at the 95th percentile, a chain that holds the outbox push and the live channel of the hub.
- [05-runner.md section 7](../spec/05-runner.md#7-terminal-recording-adr-016): pane to browser within 1 s at the 95th percentile, a chain that holds the same calls of the hub.
- [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) (status Proposed): it states a test of the 95th percentile below 100 ms and an alert at the 95th percentile for its routes.
  At the time of this decision neither its routes nor that test, the histogram `agent_hub_pulls_read_seconds` or the alert exist in the code (no route of `src/agent_hub` serves `pulls`, and the name of the histogram appears only in that ADR).
- [07-testing.md](../spec/07-testing.md) PERF-06: the hub's health may take 1 s at the 95th percentile.

Settings of the hub without a text of the specification:

- The pool of the hub process: a request waits up to 30 s for a connection (`agent_hub.app.POOL_OPEN_TIMEOUT_SECONDS`, passed to `agent_hub.db.pool.open_pool`).
- The read log: a repeated read waits up to 30 s until the first row of its key is stored (`agent_hub.http.readlog.FIRST_WAIT_SECONDS`).
- `GET /v1/health` waits up to 2 s for a connection (`agent_hub.health.routes.PROBE_TIMEOUT_SECONDS`).
- Advisory locks: the hub takes transaction-level advisory locks (`pg_advisory_xact_lock`) at 55 places of the Python code of `src/agent_hub` and in two triggers of migration `20261212172315_issue_types`.
  No request path sets a `lock_timeout` (it is set only by backup, restore, migration and storage reclaim), so a request waits for such a lock without a bound; only the statements of a task query end at their statement timeout of 10 s.
  The audit lock `AUDIT_LOCK` is taken by `agent_hub.audit.chain.append_audit` (chain.py:276), which the write audit and the first read of every read-log key run, so every request may wait for it; it is also taken at attention/store.py:253 and :338, automerge/store.py:769, capacity/marks.py:331, capacity/rebalance.py:106, capacity/stuck.py:273, contexts/watch.py:872 and :1104.
  Further `AUDIT_LOCK` places: failover/sweep.py:306 and :347, failover/watchdog.py:184, handling/settings.py:106, milestones/service.py:673 and :738, models/access.py:744, operations/jobs.py:47, operations/register.py:915, sessions/overflow.py:124, whiteboards/projection.py:134.
  The other locks, each a global key or a key per organization, workgroup, task, user or subject: `ACCESS_LOCK` models/access.py:745; `PAIRING_LOCK` agents/store.py:213 and :373; `ATTACHMENT_LOCK` attachments/store.py:98; `EVENT_BATCH_LOCK` audit/eventbatch.py:77; `CHECKPOINT_LOCK` audit/jobs.py:33; `MIGRATE_LOCK` backup/restore.py:885 and db/migrate.py:243.
  Also `hub.fx_rate` billing/fx.py:111, `hub.price_list` billing/prices.py:238, `hub.market_price` consumption/prices.py:140, `EPOCH_LOCK` community/distribution.py:76, `MESSAGE_LOCK` community/store.py:339, `CONTEXT_LOCK` and `COMMIT_LOCK` contexts/store.py:337 and :448, `PROMPT_LOCK` contexts/watch.py:865, tasks/queue.py:230 and tasks/service.py:780.
  Also `TASK_CREATE_LOCK` events/store.py:298, the CI check key events/store.py:410, `hub.host.<id>` hostbridge/service.py:213, `hub.loki.query` loki/service.py:60, `PLATFORM_LOG_LOCK` platform/log.py:221, the sync key pulls/sync.py:136, `hub.repo_watch` repos/store.py:194, `OWNER_LOCK` sessions/model_retry.py:56 and the day key telemetry/store.py:77.
  Also `vault_send:<subject>` vault/hold.py:94, `vault:<scope>` vault/store.py:461, `hub.github_delivery` and `hub.github_hook` webhooks/store.py:44 and :70, `CONFIG_LOCK` workflows/store.py:150 and workitems/store.py:153, `TREE_LOCK` workitems/store.py:502 and `KEY_LOCK` workitems/store.py:507.
  A lock taken only by a job still makes a request that takes the same lock wait (section 3).

Tests that hold a hub route, or the work behind it, to a bound that does not fit the rule; all but `tests/platform/hub/stream/test_latency.py` are marked `timing`:

- `tests/platform/hub/tasks/test_query_cost.py`: a request of the worst task-query trees within 5 s (`BUDGET`).
- `tests/platform/hub/contexts/test_pr_links_timing.py`: `GET /v1/workgroups/{wg}/pr-links` within 100 ms at the 95th percentile (`BUDGET_MS`), not for every request.
- `tests/platform/hub/contexts/test_pr_who_timing.py` and `tests/platform/hub/contexts/test_pr_who.py`: `GET /v1/me/pr-involvement` within 100 ms at the 95th percentile and at the median (`BOUND_S`), not for every request.
- `tests/platform/hub/attention/test_volume.py`: every page of `GET /v1/orgs/{org}/attention` within 5 s (`PAGE_SECONDS`).
- `tests/platform/hub/mainagents/test_volume.py`: `GET /v1/orgs/{org}/people/agents` and `GET /v1/orgs/{org}/main-agents` within 5 s (`PAGE_SECONDS`).
- `tests/platform/hub/starts/test_volume.py`: `GET /v1/orgs/{org}/session-starts` within 5 s (`SECONDS`).
- `tests/platform/hub/models/test_subscription_summary_rules.py`: the computation of `GET /v1/me/subscriptions/summary` (`agent_hub.subscriptions.summary`) within 0.5 s, 2 s and 2.5 s.
- `tests/platform/hub/stream/test_latency.py` (not marked `timing`): an event from the hub's receive to the browser's frame within 300 ms at the 95th percentile (`P95_LIMIT_SECONDS`).
- `tests/platform/hub/stream/test_terminal_e2e.py`: the median time from a key to its echo through the hub's terminal WebSocket `/v1/sessions/{session}/terminal/{request}` below 1000 ms (line 436).
- `web/e2e/volume/page-budget.ts` (the page budget): it reads the hub's time from `Server-Timing`, which ends at the start of the response, and scales its 50 ms by the calibrated slowdown of the test device; it is no proof that a call holds this rule, and the page budget itself stays as it is (section 8).

## Consequences

- `CONTRIBUTING.md` states the rule in its section "Every hub call within 100 ms", and every review asks for it (`REVIEW.md`, section "Every hub call within 100 ms (E-87)").
- A route or statement that is slow today is no permission: it is a bug until it is repaired.
- A call whose nature does not fit stays open in part D until the owner decides, with the duties of section 6 for every change that touches it; nobody else grants an exemption, also not in a pull request, a runbook or a test.
