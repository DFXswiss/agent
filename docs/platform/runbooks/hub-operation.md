# Runbook: hub operation (process, database, limits, audit)

Scope: running `agent_hub` on the hub device ([03 §1–§2](../spec/03-api.md#2-configuration-of-the-hub-agent_hub_-fail-closed-like-agent_coreconfig),
[02 §6](../spec/02-data-model.md#6-migrations), ADR-002, ADR-003, ADR-019).
The legacy hub (`python -m agent_core`, port
8787) is independent and stays untouched ([00 §7](../spec/00-overview.md#7-coexistence-with-the-legacy-code)).
Deployment behind the production name is part of the cutover plan ([CUTOVER.md](../CUTOVER.md)), not of this runbook.

## 1. Operating rules

- **Exactly one hub process per database.**
  Rate limits, the recovery-attempt limit, the live streams (SSE to
  browsers, WebSocket to devices), reminders and the `metrics` frames are held in the process.
  A second process on
  the same database splits every limit and sends reminders and frames twice (AUD-01 D-03).
  Run `agent-hub serve`
  (one uvicorn worker, the default) under a supervisor that restarts it; never start workers or replicas.
- The hub holds no secret content (zero knowledge, ADR-003), except the query text and, in memory only, the result of
  a `loki.query` (ADR-775), and the state of the core repositories' pull requests, which it reads itself and keeps in the clear (ADR-1137, rule E-83, §2.1).
  Its own secrets are the signing seed `AGENT_HUB_SIGNING_KEY`, the database credentials
  and, when production logs are set up, the read login at the log store (`AGENT_HUB_LOKI_PASSWORD`, with
  `AGENT_HUB_LOKI_URL` and `AGENT_HUB_LOKI_USER`) and, when the log store sits behind Cloudflare Access, its service
  token (`AGENT_HUB_LOKI_ACCESS_CLIENT_ID` and `AGENT_HUB_LOKI_ACCESS_CLIENT_SECRET`, both or neither, ADR-775 §2);
  and, when the reader of the core repositories is set up, the private key of its read-only GitHub App (`AGENT_HUB_GITHUB_APP_KEY`, §2.1, ADR-1137);
  keep them in the service's environment, never in files of the repository.
  The Loki password and the service token
  have no vault copy: the password is generated on the hub's host, and Cloudflare shows the token's secret only when
  it is created.
- `TEST`-variables (`AGENT_HUB_TEST_*`) are for the test suites only.
- **Update the hub before the runners.**
  A release may relax a limit the runners rely on; the hub of a release
  admits the runners of the release before it, not always the other way round.
  Example (ADR-048): runners that push
  every 100 ms meet `429` at a hub that still admits one push per 250 ms. Roll out the hub first, then the runners.
  Exception: since the hub answers an org invitation lookup only with the proof of the code (`lookup_sig`, 03-api.md
  §4.1, `contracts/changes/LOOKUP-PROOF.md`), runners and `agent-platform` tools from before that change must be
  updated before they enroll in or join an org; their platform invitations are answered as before.

## 2. Configuration (`AGENT_HUB_*`, fail-closed)

`PUBLIC_URL` (origin; its host is the WebAuthn RP ID – changing it invalidates every passkey), `DATABASE` (writer
DSN), `SIGNING_KEY` (Ed25519 seed hex), `HUB_KEY_ID` (`[a-z0-9-]{1,64}`), `PLATFORM_ROOT_KEY`, `HOST`, `PORT` (8788),
`STATIC_DIR`, `DEVICE_ONLINE_SECONDS` (30), `PLATFORM_BUDGET_USD_PER_ORG_DAY` (empty = unlimited), `MODEL_CATALOG`,
`TRUSTED_PROXIES`, `FORWARDED_HEADER` (§4), `DOWNLOADS_DIR` (optional; the runner downloads of an own device,
ADR-074 §7), `COMMIT` (the full SHA of the commit the hub image was built from; set in the image from its build
argument, never in the host's environment file; unset or malformed is reported as `unknown` by `GET /v1/health` and
never stops the start; a hub from before this setting refuses it, so an environment's image build sets it only once
the environment's branch contains it, [platform-release.md §0.1](platform-release.md#01-which-commit-runs)).
`OWNER_DATABASE` is for `migrate` and `restore` only and refused in the hub process.
Any other `AGENT_HUB_*` name is refused; the
error names the variable and the rule, never the value.

**One set per environment** ([ADR-758](../adr/758-three-environments-each-follows-its-branch.md) section 4).
There
are three hubs - DEV (`https://dev-agent.dfx.swiss`, branch `develop`), STG (`https://stg-agent.dfx.swiss`, branch
`staging`) and production (`https://agent.dfx.swiss`, branch `main`) -, each with its own database and its own
values; DEV and STG never get a secret, a key or data of production.
An operator registers for a new environment:

- What: `PUBLIC_URL`
  - Per environment: the environment's origin; its host is the WebAuthn RP ID, so accounts and passkeys exist per environment
- What: `SIGNING_KEY`, `HUB_KEY_ID`
  - Per environment: a new Ed25519 seed and a key ID that names the environment; never the seed of another hub
- What: `PLATFORM_ROOT_KEY`
  - Per environment: a root key generated for the environment; the operator CLI is enrolled per environment
- What: `DATABASE`, `OWNER_DATABASE`
  - Per environment: a database with its own two roles and passwords; no dump, restore point or export of production is loaded
- What: `TRUSTED_PROXIES`, `FORWARDED_HEADER`
  - Per environment: the environment's own reverse proxy (§4), with a certificate for its host
- What: web build (`STATIC_DIR`)
  - Per environment: built with the environment's root key (`VITE_PLATFORM_ROOT_KEY`): the key is compiled in, so the hub image of one environment never serves another
- What: DNS and certificate
  - Per environment: the environment's host; no further name is needed
- What: GitHub
  - Per environment: a GitHub App and an OAuth App of its own for the device flow (client IDs and app slug in the runner's settings `AGENT_RUNNER_GITHUB_CLIENT_ID`, `AGENT_RUNNER_GITHUB_OAUTH_CLIENT_ID`, `AGENT_RUNNER_GITHUB_APP_SLUG`;
    the device flow has no callback address), and a CI app under its own name (`agent-ci setup --name`) with `task_url` of the CI configuration set to the environment's origin
- What: model access
  - Per environment: model provider keys, management key and operator subscriptions of its own; never those of production
- What: runner devices
  - Per environment: paired with this hub only (`AGENT_RUNNER_HUB_URL`, `AGENT_RUNNER_PLATFORM_ROOT_KEY` of the environment); a device serves one environment
- What: operator CLI and sessions
  - Per environment: `--hub` names the environment's origin; the passkeys, accounts and enrollments of another environment do not exist here

Nothing is registered for push (the hub creates its VAPID key in its own database) or for passkeys (bound to the
host of `PUBLIC_URL`).

### 2.1 The reader of the core repositories' pull requests (ADR-1137, rule E-83)

The hub reads the pull requests of the core repositories of `docs/a38.md` itself with a read-only GitHub App of its own.
Only production runs the reader: one App installation is one rate limit bucket.
STG and DEV leave the variables unset, or get an App of their own.
The variables below exist from the release that carries the App client of ADR-1137 on; a hub before it refuses every unknown `AGENT_HUB_*` name, so set them only once the environment's branch contains that release.
Without them the reader does not run and every answer of the pull request routes says `reader: "not_configured"`.

1. **The webhook secret** (platform operator): `agent-platform github webhook create --owner DFXswiss` (or `POST /v1/platform/github-hooks {"owner":"DFXswiss"}`) answers the secret once; keep it only for the next step.
   A second hook of the same owner is a rotation (ADR-798 A1.2): the older secret ends after one day.
   Within that day, enter the new secret in every webhook of DFXswiss that is signed with the older one, or remove that webhook at GitHub:
   - the organization webhook (DFXswiss → Settings → Webhooks, ADR-798 A1.7 step 2), where it still exists;
   - the webhook of the DFX GitHub App of ADR-681 (the App's settings → Webhook), where ADR-798 A1.7 step 4 was carried out.

   Which of them exist and deliver shows `agent-platform github webhook list` (`last_delivery_at` per hook) and GitHub's "Recent Deliveries" of each webhook.
2. **The App** (an owner of the GitHub organization DFXswiss): Settings → Developer settings → GitHub Apps → New GitHub App.
   - Name: one that says it reads for the hub; homepage: the hub's origin; installable only on this account.
   - Webhook: active, URL `https://agent.dfx.swiss/v1/github/webhooks`, content type JSON, the secret of step 1.
   - Repository permissions, each "Read-only": Metadata, Pull requests, Contents, Checks, Commit statuses, Issues, Actions; no organization or account permission and no write permission.
   - Events: Pull request, Pull request review, Pull request review comment, Issue comment, Check run, Check suite, Status, Push, Issues.
3. **Key and installation**: generate a private key (a `.pem` file) on the App's page, install the App on DFXswiss for all repositories (or at least every core repository, the private ones included), and note the App ID and the installation ID (the number in the installation's settings URL).
4. **The hub's service environment** (the same place as the other secrets of section 1, never a file of the repository):
   - `AGENT_HUB_GITHUB_APP_ID`: the App ID.
   - `AGENT_HUB_GITHUB_APP_INSTALLATION_ID`: the installation ID.
   - `AGENT_HUB_GITHUB_APP_KEY`: the private key, the whole `.pem` file in base64 on one line (`base64 -w0 key.pem`); delete the downloaded file afterwards.
   - `AGENT_HUB_CORE_REPOS_ORG`: the ID of the DFX organization in this environment.
   - `AGENT_HUB_CORE_REPO_ALIASES`: the names of the core repositories `docs/a38.md` does not name, as `api=DFXswiss/<name>,internal=DFXswiss/<name>`.
5. Restart the hub; the summary route `GET /v1/orgs/{org}/pulls/summary` names every core repository with its `read_at`, and an error per repository (`not_installed`, `forbidden`, `alias_unmapped`) says what is missing.

Rotating the key: generate a new private key on the App's page, replace `AGENT_HUB_GITHUB_APP_KEY`, restart, then delete the old key at GitHub.
A lost key is revoked by deleting it on the App's page; the App can only read, never write.

Rotating the webhook secret (a platform operator and an owner of DFXswiss together, all within one day):

1. `agent-platform github webhook create --owner DFXswiss` answers the new secret once; the older secret stays valid for one more day.
2. Enter the new secret in every webhook of DFXswiss that delivers to the hub: the organization webhook (where it exists), the webhook of the DFX GitHub App of ADR-681 (where it exists) and the webhook of this reader App (step 2 above).
3. In GitHub's "Recent Deliveries" of each of them, redeliver one delivery and check that the hub answers `200`; `agent-platform github webhook list` shows a `last_delivery_at` for the new hook.
4. The older hook ends by itself after the day, or at once with `agent-platform github webhook retire --id <id>` once step 3 succeeded for every webhook.

A webhook missed in step 2 is refused (`401 signature_invalid`, counted per reason) once the older secret ended; the reconciliation keeps the core repositories at most 60 seconds behind meanwhile, but every other use of the deliveries (ADR-798) waits for its fallback.

## 3. Database and start

1. PostgreSQL database `agent_hub`, schema `hub`, two roles: the owner (migrations) and the writer (hub process;
   append-only tables are protected by grants and triggers).
2. `AGENT_HUB_OWNER_DATABASE=<owner DSN> AGENT_HUB_DATABASE=<writer DSN> agent-hub migrate` – applies new migrations,
   refuses a changed checksum, prints `unchanged` when nothing is new.
   Run before every start of a new release
   ([platform-release.md](platform-release.md)); when it has a pending migration, right after a restore point of the
   database (ADR-618 §1): the way back from a release with a migration restores that point and starts the older
   release.
   Before it,
   `agent-hub migrate --plan --list` (same variables, read-only) prints `plan <applied> <pending>` and the pending
   versions, a late one marked `late`; the release checks that every applied version is in the image and that the
   image's versions are the applied plus the pending ones (sets, not counts; ADR-504 §9).
3. `agent-hub serve` (or `python -m agent_hub`).
   Health: `GET /v1/health` (`{"ok":true,"version":…,"commit":…}`).
   The web client is served from `STATIC_DIR` (`index.html` no-cache, hashed assets immutable).
4. After a release, check that `commit` of `GET /v1/health` is the release commit ([platform-release.md
   §0.1](platform-release.md#01-which-commit-runs)), and compare the build hash on `/security` with the published one.

## 4. Rate limits and many users behind one address

Limits per minute ([03 §1](../spec/03-api.md#1-conventions)), token buckets with one minute of burst:

| Class | Limit | Key |
|---|---|---|
| anonymous (unsigned requests, enrollment, invitation lookup, registration and recovery begin) | 30 | **source** (IPv4 address, IPv6 /64) |
| failed signature checks | 30 | source (IPv4 address, IPv6 /64) |
| browser session | 600 | session key |
| device | 6000 | device key |
| platform root (operator CLI) | 600 | root key |

**Source address.**
Without further settings the source is the TCP peer.
The hub serves plain HTTP and WebAuthn
needs HTTPS, so production always has a TLS reverse proxy in front: set `AGENT_HUB_TRUSTED_PROXIES` to the proxy's
address or network and, if the proxy writes `Forwarded` instead of `X-Forwarded-For`, `AGENT_HUB_FORWARDED_HEADER=forwarded`.
The hub then takes the rightmost untrusted address of that one header (KOR-06; prefix length 0, networks with host
bits and IPv4-mapped networks are refused at start).
**Without these settings behind a proxy, all users share one
anonymous bucket.**
The per-source limits (anonymous, failed signature checks and the 5 recovery begins per hour)
count an IPv4 source by its address and an IPv6 source by its /64 network, like the per-source limit of pairings.
Each class keeps its own bucket store, so many new sources never displace the bucket of a key.

**Idle connections behind a proxy.**
`agent-hub serve` keeps an idle HTTP connection for 120 s (uvicorn's default
would be 5 s).
On every hop the client must close an idle connection before the server does, otherwise a request sent
at that moment is lost (KOR-18).
So the reverse proxy must reuse its upstream connections to the hub for **less than
120 s** (cloudflared `originRequest.keepAliveTimeout`, default 90 s; nginx `keepalive_timeout` of an upstream block,
default 60 s), and its own idle limit towards the clients must stay above the runner's 2 s (edges keep idle
connections for minutes).
**Symptom of a wrong order:** runners log `push_failed reason=hub_unreachable reused=yes`
in bursts, or the proxy reports upstream connections reset by the hub.

**Effect behind NAT:** many users behind one public address (office NAT) still share the anonymous and the
failed-signature bucket of that address.
**Symptom:** `429 rate_limited` with `Retry-After` on sign-in, invitation
acceptance, registration or recovery while signed-in use keeps working.
**Configuration:** the limits themselves are
constants of `agent_hub/http/limits.py` in v1 (no setting); onboarding a team in one room may wait up to a minute.

## 5. Audit and integrity

- `agent-hub audit verify` checks the global audit chain and the newest checkpoint of the hub key (exit 0 ok, 1 broken,
  2 configuration error, 3 database unavailable).
  Run it daily and after every incident or restore.
- **Operator commands run in a container of their own, never in the hub.**
  `agent-hub audit verify` and
  `agent-hub export` read the whole audit chain or a whole organization.
  Run them in a container of their own (a
  one-off container of the hub image with the hub's environment and its own memory limit, at least 512 MiB), never
  with `exec` inside the hub's container and never in the memory of the hub process: there they share the hub's memory
  limit, and an out-of-memory kill ends the live hub.
  `audit verify` runs beside the running hub; the exports of all
  organizations run while the hub is stopped, so that their files show one state of the hub and restore together
  ([export-restore.md](export-restore.md) §2).
  Both commands stream in blocks bounded by bytes, so their memory does
  not grow with the database.
- A broken chain is an incident: stop the hub, keep the database for analysis, restore from the last verified export
  ([export-restore.md](export-restore.md)).

## 6. Faults

| Symptom | Cause | Remedy |
|---|---|---|
| start exits `config_invalid …` | missing or malformed setting | fix the named variable |
| browsers show "inconsistent membership history" (`log_rollback`/`log_fork`) | the hub served an old or forked log | treat as incident; compare heads; do not "fix" logs in the database |
| devices offline in the UI while running | WebSocket blocked, clock skew, `DEVICE_ONLINE_SECONDS` too low | `agent-runner doctor` on the device (hub, clock) |
| `503` with retry under load | audit-lock deadlock, retried once (decisions HUB-06/HUB-10/HUB-12) | transient; repeated: check database load |
| reminders or monitoring values appear twice | more than one hub process | stop the extra process (§1) |
| a route or statement over 100 ms | slow statement, lock wait, a held request | §7 |

## 7. Durations of requests and statements (the 100 ms rule)

Owner rule of 2026-12-14: every API call of the hub answers within 100 ms, server-side, from the request received to the response sent, per route, for every request.
The hub measures every request and every database statement itself (`agent_hub.http.timing`, [08 §3.1](../spec/08-monitoring.md#31-durations-of-hub-requests-and-statements)).
The figures are those of the one hub process (§1) since its start.

**Where the durations are.**

- One log line per request on the logger `agent_hub.timing` (INFO, on the hub's standard error like the placement lines):
  `hub.request method=GET route=/v1/tasks/{task} kind=plain status=200 ms=12.3 budget=ok statements=4 db_ms=3.1`.
- `status=499` means that no response start was sent for an HTTP request: the client left while the hub read the request body, or the request ended without an answer.
  A client that leaves later is recorded with the status and the full duration of the answer the hub still produced, which the server drops, so `499` does not count every client that left.
- A WebSocket has `status=101` when it was accepted, `403` when it was closed before, and `500` when its app failed before it was accepted or closed.
- One log line per statement over 100 ms on the same logger (WARNING):
  `hub.statement owner="GET /v1/tasks/{task}" ms=131.0 statement=5f0c2a9e1b7d sql="SELECT ... WHERE id = %s"`.
- The textfile `agent_hub.prom` (job `storage.textfile`, every minute, only with `AGENT_HUB_TEXTFILE_DIR`): per route the histogram `agent_hub_request_duration_seconds`, the counter `agent_hub_requests_over_budget_total` and the longest request of the last interval; per statement shape and owner the count, the time, the count over 100 ms and the longest of the last interval.
- `route` is the route's template, never the concrete path; `(unmatched)` is a request no route serves, and `OTHER` a method no route has.
- `kind` is `plain` (timed until the response is fully sent), `stream`, `long_poll` or `websocket` (timed until the response starts, a WebSocket until it is accepted or closed, or until it ends without either).
- `owner` is what ran the statement:
  - a request, by its route (`GET /v1/tasks/{task}`), until its line is written;
  - after that, `GET /v1/x (open)` for what an open stream, long poll or WebSocket and the tasks it started still run, and `GET /v1/x (late)` for what a task of a plain route runs after the answer;
  - a periodic job (`job monitoring.rollup`);
  - the worker thread of a signal area (`signal scheduler`, `signal notifications`, `signal device`, `signal modes`, `signal invites`, `signal push`);
  - a thread of the live bus (`thread live_bus.listen`, `thread live_bus.send`);
  - the pool itself (`thread pool`): the settings of a new connection, and the `ROLLBACK` of a connection returned inside a transaction and the reset after every borrower, which the pool runs in its own threads once the connection is back;
  - a task of the process (`task lifespan` for the start and the shutdown, `task read_log` for the read-log writer, `task live.leases` for the watch leases of the live service);
  - `(unattributed)`: a statement none of these claims; the running hub has none (a test pins it), so a statement there names a new way work left its owner.
- Timed on every pooled connection (`agent_hub.db.pool.open_pool`): every `execute` and `executemany` of a client-side cursor, and every command psycopg sends on the connection itself.
- Those commands are `BEGIN`, `SAVEPOINT`, `RELEASE`, `COMMIT`, `ROLLBACK` and `ROLLBACK TO SAVEPOINT` (a `transaction()` block, `commit()`, `rollback()`, the end of a `with connection` block), `FETCH`, `MOVE`, `CLOSE` and `SELECT PG_CURSORS` (a server-side cursor), `PREPARE TRANSACTION`, `COMMIT PREPARED`, `ROLLBACK PREPARED` and `DEALLOCATE`.
- Their `statement` is that fixed name (`agent_hub.http.timing.COMMANDS`), never a savepoint, cursor or transaction name; any other command psycopg might send counts as `OTHER COMMAND`.
- A `COMMIT` waits for the WAL flush and runs the deferred constraints, so a slow commit shows as a statement `COMMIT` of its owner and in its `db_ms`.
- Not timed: the `DECLARE` of a server-side cursor, which runs its query on the server (`agent-hub export`, the digests of `agent-hub rebuild-projections`, `agent-hub storage-cleanup`; its `FETCH`es, which return the rows, are timed), and the listening connection of the live bus.
- Not timed either: `agent-hub migrate`, `agent-hub restore` and `agent-hub storage-reclaim`, which connect as the owner outside the pool, with everything they send; the one `COPY` of the hub is that of `restore`.
- A command of the command line that opens a pool (`agent-hub export`, `rebuild-projections`, `storage-cleanup`, `audit verify`, `billing`, `consumption` and `ui-health`) times its statements in its own process: its figures end with it, and a statement over 100 ms writes its WARNING line there (without a log configuration of the command, Python prints it on standard error).
- `statement` is a short hash of the statement's text with every value replaced by `?`; `agent_hub_statement_info` names the start of that text.
- A comment inside a statement (`--`, `/* */`) is part of its shape, as static text of the code.
- A statement whose text holds a constant the hub does not recognise shows only `(statement <hash>)`, and the empty statement psycopg_pool 3.2.2 and later sends to check a lent connection (`execute("")`) is `(empty statement)`.
- psycopg_pool 3.2.0 and 3.2.1 check a lent connection with `SELECT 1`, which counts as `SELECT ?`.
- No line and no figure carries a parameter value, a body, a header, a token, a query string or a client address.

**List the routes over 100 ms.**

- From the log: `grep 'hub.request ' | grep 'budget=over'`, then count by `route` and `kind`.
- From Prometheus, the routes with answers over 100 ms in the last hour: `sum by (method, route, kind) (increase(agent_hub_requests_over_budget_total[1h])) > 0`.
- Their 95th and 99th percentile: `histogram_quantile(0.99, sum by (route, le) (rate(agent_hub_request_duration_seconds_bucket[1h])))`; the median with `0.5`.
- Their maximum: `max_over_time(agent_hub_request_duration_seconds_max[1h])`.
- A `stream`, `long_poll` or `websocket` route is listed with its kind, so it is told apart from a route that answers at once.

**List the statements over 100 ms.**

- From the log: `grep 'hub.statement '`; each line names its owner, its duration, its hash and the start of its text.
- From Prometheus: `sum by (owner, statement) (increase(agent_hub_statements_over_budget_total[1h])) > 0`, joined with `agent_hub_statement_info` on `statement` for the text.
- The statements that cost a route most: `topk(10, sum by (statement) (rate(agent_hub_statement_seconds_total{owner="GET /v1/tasks/{task}"}[1h])))`.
- `db_ms` of a request line against its `ms` tells time in the database - its statements and its `BEGIN`, `COMMIT` and `ROLLBACK` - from time outside it (a lock in the process, waiting for a pooled connection, a held request, the event loop).

**Cost.**
One request line is about 120 bytes, and a statement over 100 ms adds one line of about 200 bytes.
Measured on 2026-12-14 in a 4-CPU Linux VM against a local PostgreSQL 16: the bookkeeping of a statement costs 0.4 to 0.6 µs and that of a request 1.3 µs (5.5 µs with its line written).
A `SELECT 1` through the timed cursor took 10 to 18 µs longer than through a plain one, on a round trip of 180 to 260 µs.
The counters live in the process: a restart starts them again at 0, which `rate` and `increase` take into account.
