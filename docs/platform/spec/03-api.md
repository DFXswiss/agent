# 03 API contracts

> As built: where the implementation refines or deviates from this document, see the register
> [`spec-deviations.md`](../spec-deviations.md#03-api) (DOC-01).

Status: binding.
Every request and response body, WebSocket frame, guest-control message, MCP tool and event
body of this document has a JSON Schema in `contracts/` (`contracts/api/<name>.{request,response}.json`,
`contracts/ws/`, `contracts/guest/`, `contracts/mcp/`, `contracts/ops/`, `contracts/events/`).
The schemas are
written in M0 from this document; afterwards the schema files are authoritative for field-level details and
this document for semantics.
Both implementations validate inbound messages against the schemas in tests
(contract tests, `07-testing.md` §4).

Rule [E-66](../KONZEPT.md#e-66): the hub does not delete what it received.
Where this document says that the hub
deletes, purges, prunes or replaces a row, the answers of the API change as described, but the old row is kept,
unreadable by any API (`02-data-model.md` principle 6 and §2.10; each such place below says what is kept); the exempt
places and their reasons are listed there.

## 1. Conventions

- Topic: Base path
  - Rule: `/v1/`.
    JSON UTF-8, `Content-Type: application/json`.
    Unknown fields in requests → `400 request_invalid` (`additionalProperties: false` everywhere), also a query parameter a route does not declare.
    A path below `/v1/` that no route serves is `404 not_found` for every method and whatever its query parameters: an unknown route has no parameters to get wrong, and a route of a switched-off feature (§4.1) answers exactly like a route that never existed.
- Topic: Bytes
  - Rule: b64u (no padding).
    IDs UUIDv7 text.
    Times ISO-8601 UTC with milliseconds.
- Topic: Errors
  - Rule: HTTP status + compact body `{"error":"<code>"}`; optional `"detail"` with non-confidential structured data (e.g. `{"pointers":["/params/repo"]}`, `{"expected_seq":17}`).
    Codes: §11.
    Never exception or database text.
- Topic: Signed requests
  - Rule: `agent-request-v1` exactly as in `agent_core.signing.request_text`: lines `agent-request-v1`, key ID, METHOD, host, target (path + `?query` as sent), time (`YYYY-MM-DDTHH:MM:SSZ`), nonce (b64u 16 B), `sha256_hex(body)`.
    Headers `Agent-Key`, `Agent-Time`, `Agent-Nonce`, `Agent-Signature`.
    Window 120 s, nonce replay store 600 s, body ≤ 1 MiB unless stated (event batches ≤ 4 MiB).
    The nonce's transaction commits without waiting for the disk (`synchronous_commit` off for that transaction only, `agent_hub.http.nonces`): a request that stores anything flushes it with its own synchronous commit, any other request's nonce reaches the disk within three times `wal_writer_delay`.
- Topic: Key IDs
  - Rule: browser: `session.<32 hex>` (P-256 raw `r‖s` signature, `agent_core.passkey.encoding.verify_session_signature`); device: `device.<32 hex>` = device UUID without dashes (Ed25519); agent: `agent.<32 hex>` = agent ID without dashes (Ed25519; acts for its user within the scope of `11-agent-access.md` §6);
    access key **(new, ADR-563, AUTH-04)**: `key.<32 hex>` = the access key's ID without dashes (Ed25519; the account itself, with every right of a browser session of the account, `04-crypto.md` §4.16).
- Topic: Signed responses
  - Rule: Hub signs every non-streaming response to a signed request with `agent-response-v1` (`Agent-Hub-Key`, `Agent-Hub-Time`, `Agent-Hub-Signature`).
    Runners MUST verify (pinned hub key); browsers SHOULD.
    Streaming responses (SSE `/v1/stream`, the WebSocket upgrade `/v1/device/ws` and its frames) are **not** response-signed: they carry hints or data that is itself signed (events, log entries, wraps).
    Long polls are ordinary signed responses.
    The long poll and the streams of the hub that ADR-1191 section 5 lists by name are open calls under rule [E-87](../KONZEPT.md#e-87) until the owner decides ([ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) sections 5 and 6).
- Topic: Root-signed requests
  - Rule: Operator CLI requests (`POST /v1/platform/log`, `GET /v1/platform/enrollments`) use `agent-request-v1` with key ID `platform-root`, signed by the platform root key (Ed25519); the hub verifies against `AGENT_HUB_PLATFORM_ROOT_KEY`.
- Topic: Idempotency
  - Rule: Every create request carries a client-generated ID (`task_id`, `event.id`, `operation_id`, `request_id`).
    Repeating a request with identical content returns the original result with `200` and `"replayed":true`; different content with the same ID → `409 id_conflict`.
- Topic: Connections
  - Rule: HTTP/1.1 keep-alive.
    The hub keeps an idle connection for 120 s (`agent-hub serve`); every client reuses an idle connection for a shorter time than any server or proxy on its route keeps it (runner: 2 s), so the client, not the server, closes an idle connection.
    A reverse proxy in front reuses its upstream connections for less than 120 s. A runner request that fails on a reused connection before any byte of the answer arrived is sent once more (exactly once; the broken connection is dropped), newly signed with the same body; byte-identical repeats are harmless for every device endpoint (Idempotency, `origin_seq`, `seq`, stored credential bytes).
    The same holds for the copy of a late outbox push, which may reach the hub while the first request is still being processed (the device's stream row serialises them, ADR-050).
    Answers that do not verify are never repeated (KOR-18, `05-runner.md` §2.3).
- Topic: Response time
  - Rule: Every route of the hub answers every single request within 100 ms, and no database statement behind a route takes longer ([E-87](../KONZEPT.md#e-87), [ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md)).
    The measure runs at the hub from the moment its server hands the request (request line and headers) to the application to the last byte of the answer handed to the transport, or to the end of the hub's work when the client leaves first, receiving the body and every wait inside the hub included (ADR-1191 section 2).
    Work that needs longer is rebuilt (ADR-1191 section 4); a call over the bound is a bug.
    Each wait, hold or timeout of this document that ADR-1191 section 9 lists is open as a place under rule [E-87](../KONZEPT.md#e-87) until the owner decides or its repair is merged ([ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) sections 6 and 9).
    Which calls are open and what a pull request that touches a call must show is stated in ADR-1191 section 6.
    The page budget of `06-web.md` section 12.2a (50 ms for the requests a held page waits for) stays the stricter bound where it applies.
- Topic: HEAD
  - Rule: Every route that answers `GET` answers `HEAD` with the status and headers of that `GET` (`Content-Length`, `Cache-Control`, security headers) and no body; rights, rate limit and read log as for the `GET`; the route ends after its response start, so the runner package is not read and a stream is closed at once (HOT-19).
- Topic: Pagination
  - Rule: Logs and events: ascending, `?after=<seq>&limit=<n>` (default 200, max 1000), response `next_after`; the events of a scope also newest first with `?before=<scope_seq>` (excludes `after`; response `next_before`).
    Lists: newest first, `?before=<opaque>&limit=` (default 50, max 200), response `next_before`; the opaque cursor is the b64u of the canonical `{"at","id"}` of the row's sort key, ties ordered by the ID.
    No endpoint answers without a bound (ADR-086 §2, KOR-35); the lists that were complete before take `before`/`limit` optionally and answer without them as before, cut at a hard cap with `truncated: true`: `GET /v1/whiteboards/{entry}/history` (cap 10 000;
    paged: newest first, `before=<scope_seq>`), `GET /v1/orgs/{org}/invites`, `GET /v1/platform/invites` (cap 1 000), `GET /v1/orgs/{org}/devices`, `GET /v1/workgroups/{wg}/device-candidates` (cap 10 000; pages in the order `enrolled_at DESC, id DESC`), `GET /v1/platform/enrollments` (its log: paged ascending with `after`/`limit`, default 200, max 1000, `next_after`;
    unpaged the whole log up to 10 000 entries, a longer one `400 request_invalid` with detail `paging_required` – never a cut log, which an old operator CLI would verify and extend), `GET /v1/monitoring/overview` (at most 2 000 sessions, the most recently active first, `sessions_total`, `truncated`), `GET /v1/workgroups/{wg}/charges` (cap 200) and `GET /v1/tasks/{task}/charges` (cap 10 000;
    both page newest first by the UUIDv7 task or session ID, cursor time 0; `12-billing.md` section 6).
    Key material (`/v1/wraps`, catch-up, device wraps) and the membership of `GET /v1/orgs/{org}` stay complete by design.
    A hub older than these parameters refuses them with `400 request_invalid`; a client then repeats the request once without them.
- Topic: Rights
  - Rule: Every endpoint lists its right (§3).
    Missing right → `403 forbidden` (never reveals existence of foreign objects: unknown and forbidden IDs both return `404 not_found` for reads, `403 forbidden` for writes on known scopes).
- Topic: Read log
  - Rule: Every authenticated `GET` appends an `audit` row `read.<resource>` before its answer leaves the hub (a read that cannot be recorded is `503 unavailable`); repeats of the same read key (actor, target, scope IDs, result, query) within 300 s are counted in one `audit.repeat` row at the end of the window;
    the position parameters a feed route declares (`read_cursor`: `cursor` of `GET /v1/device/pull`, `after` of `GET /v1/device/github-events`, `after` of `GET /v1/scopes/{scope_id}/events`) are no part of the query in the key, so the polls of one feed by one reader repeat one key (ADR-063 §3, addendum of 2026-12-14);
    `before`, which pages back through history, stays part of the key;
    `GET /v1/stream` writes `read.stream` and `read.stream.terminal` per watched session (ADR-063 §3).
    While another transaction holds the global audit lock, the read does not wait for it: its row is committed to `hub.audit_read_wait` before the answer leaves and appended to `audit` by the read log's sweeper, whose passes run every 5 s and go on while the lock is free, with no promise of a time (ADR-063 §3, amendment of 2026-12-18; `02-data-model.md` §2.9).
    How many rows wait and since when, `GET /v1/orgs/{org}/audit/verify` answers in `reads_waiting`.
- Topic: Write audit
  - Rule: Every `POST`/`PUT`/`PATCH`/`DELETE` that reached its route leaves a committed audit row: the route's own, else `request.write` (generic routes, unchanged repeats); a refusal without an own refusal row gets `request.refused` in a transaction of its own, after the rollback; refusals before a principal is known and `429` are not audited per request (ADR-063 §1).
- Topic: Rate limits
  - Rule: Anonymous endpoints: 30/min per source (an IPv4 address or an IPv6 /64 network; also the key of the failed-signature limit and of the recovery limit); recovery as in `04-crypto.md` §5.5;
    password login, passphrase unlock and a proof ceremony with `ke1` (ADR-563 §3.6) like the recovery: 5 per hour per source and 20 per day per handle or credential, every `begin` counting and a successful `finish` returning its count (an OPAQUE registration `begin` evaluates a fresh record's OPRF key, never an existing one's, and is no guessing oracle, `04-crypto.md` §4.17);
    signed endpoints: 600/min per browser session key and 6000/min per device key (runners start an outbox push at most every 100 ms and send a late push once more at most every 2 s; the outbox paces each device on its own, §6.1, ADR-048, ADR-050); open browser live streams (§5): at most 32 per user and hub process, counted over every key of the user.
    `429 rate_limited` with `Retry-After`.
- Topic: Security headers
  - Rule: `Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; font-src 'self'; manifest-src 'self'; worker-src 'self'; base-uri 'none'; form-action 'self' http://127.0.0.1:*; frame-ancestors 'none'`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cross-Origin-Opener-Policy: same-origin`,
    `Permissions-Policy: publickey-credentials-get=(self), publickey-credentials-create=(self)`.
    **Amended by ADR-563 §11.2 (ADR-019; the header and its test change with AUTH-02):** `script-src 'self' 'wasm-unsafe-eval'` – the same-origin scripts may compile WebAssembly (the OPAQUE module, which travels inside an SRI-covered chunk of the build); inline script and `eval` stay forbidden; every other directive is unchanged.
    Every API answer to a signed-in caller of a route that needs a signed caller carries `Server-Timing: hub;dur=<ms>`, the hub's own time of the answer (06-web.md section 12.2a); an anonymous answer and every answer of a route open to anonymous callers carry none.

## 2. Configuration of the hub (`AGENT_HUB_*`, fail-closed like `agent_core.config`)

`PUBLIC_URL` (origin; host = WebAuthn RP ID), `DATABASE` (writer DSN), `OWNER_DATABASE` (migrate only; forbidden
in the hub process), `SIGNING_KEY` (Ed25519 seed hex), `HUB_KEY_ID`, `PLATFORM_ROOT_KEY` (b64u), `HOST`, `PORT`
(default 8788), `STATIC_DIR` (default package `static/`), `DEVICE_ONLINE_SECONDS` (30), `PLATFORM_BUDGET_USD_PER_ORG_DAY`
(empty = unlimited), `MODEL_CATALOG` (path of the model catalog file, same format as the runner's, source of `/v1/config.models`),
`CONTEXT_MAX_OBJECT_BYTES` (32 MiB per context checkpoint since the ADR-111 addendum of 2026-12-08, 8 GiB before; checkpoints only), `LOG_MAX_OBJECT_BYTES` (8 GiB per log, the former shared object limit; it bounds nothing since the hub stores no log, ADR-080 addendum of 2026-12-12;
1 to 2^53−1 bytes, ADR-111 addendum 2026-12-08), `CONTEXT_KEEP` (1 complete checkpoint per task since HOT-37, 1–1000), `CONTEXT_CLOSED_DAYS` (days after the close at which a task's checkpoints and logs go: 30, 1–3650),
`TEXTFILE_DIR` (absolute path of the node_exporter textfile directory for `agent_hub.prom`; unset: no file; ADR-111 §4),
`DATA_VOLUME_DIR` (absolute path of an existing directory on the database's file system; unset: its size and free space are not measured; ADR-111 addendum 2026-12-07),
`CONTEXT_ORG_BYTES` (200 GiB of checkpoints per organisation; all three ADR-072 §6, 1 to 2^53−1 bytes).
`BACKUP_STATUS_DIR` is the absolute path of an existing directory, mounted read-only, in which the backup script of the hub host writes `agent_hub_backup.prom`; unset, `GET /v1/health/backup` answers `404 not_found` (§4.1).
`HEALTH_SUBSCRIPTION_ORG` is the ID (lower-case UUID) of the one organization whose subscriptions `GET /v1/health/subscriptions` counts, and `HEALTH_SUBSCRIPTION_TOKEN_SHA256` the SHA-256 (64 lower-case hex) of that route's dedicated read-only token (the token itself lives only in the reading monitor's deployment environment, never in a repository or the hub's environment);
both or neither, unset that route answers `404 not_found` (§4.1); one without the other or a malformed value stops the start.
`HUB_KEY_ID` MUST match `[a-z0-9-]{1,64}` (required by the reused `HubSigner`).
Tests: `AGENT_HUB_TEST_POSTGRES`.
`TRUSTED_PROXIES` (comma-separated addresses or networks; empty = none) and `FORWARDED_HEADER` (`x-forwarded-for`
default, or `forwarded`; refused without trusted proxies): behind a trusted reverse proxy the source address of the
per-source limits is the rightmost untrusted address of that one header (KOR-06).
`DOWNLOADS_DIR` (absolute path of an
existing directory; no default, unset = no downloads): the download area of an own device (ADR-074 §7, below).
`LOKI_URL` (an `https` base URL of the log store), `LOKI_USER` (default `agent-hub`) and `LOKI_PASSWORD` (the secret,
generated on the hub's host and kept only in its environment file, no vault copy): the hub's one read login for
`loki.query` (ADR-775 §2); URL and password together or not at all (none: every log query is refused
`upstream_error`).
`LOKI_ACCESS_CLIENT_ID` and `LOKI_ACCESS_CLIENT_SECRET` (printable ASCII without spaces, 1-256):
the Cloudflare Access service token in front of the log store, sent as `CF-Access-Client-Id` and
`CF-Access-Client-Secret` on every request of `loki.query`; both or neither (neither: no such header), and only with
URL and password, otherwise the hub does not start.
`COMMIT` (the full SHA of the commit the hub image was built from,
set in the image from its build argument, never in the environment file of a host): reported by `GET /v1/health`
(§4.1); the one setting that never stops the start - unset or anything but 40 hex characters is reported as
`unknown`.
A hub from before `COMMIT` refuses it like any unknown name, so an environment's image build sets it only
once the environment's branch contains it (`../runbooks/platform-release.md` §0.1).
`SLOW_REQUEST_MS` (1 to 600000, default 1000): a request that takes longer writes the log line `hub.slow`, and an event loop that does not answer for longer writes `hub.stall` (`08-monitoring.md` §3.1).
A hub from before `SLOW_REQUEST_MS` refuses it like any unknown name, so an environment sets it only once its branch contains it.
Any other `AGENT_HUB_*` name is refused (`AGENT_HUB_TEST_*` belongs to the test suites).

**Runner downloads (ADR-074 §7).**
`GET /downloads/runner/{name}` (anon, outside `/v1/` like `/agents.md` and
`/build-manifest.json`, not in `contracts/api/INDEX.json`) serves the files of `<DOWNLOADS_DIR>/runner/` unchanged; the
hub never signs or changes them.
`latest.json` (`application/json`) and `latest.json.sig`
(`text/plain; charset=us-ascii`) with `Cache-Control: no-cache`; `DFX-Agent-Runner-<YYYY.MM.DD.HHMM>.pkg`
(`application/octet-stream`) with `public, max-age=31536000, immutable`.
Any other name, a missing file, a symbolic
link, a path resolving outside `runner/` or an unset `DOWNLOADS_DIR` → `404 not_found`.

**One hub process per database.**
Rate limits, the recovery limit, the live streams (SSE/WebSocket fan-out),
reminders and the `metrics` frames are held per process; several processes on one database would split the limits
and send reminders and frames twice (HUB-15, HUB-16; AUD-01 D-03).
The hub is operated as exactly one process
(`agent-hub serve`, single uvicorn worker); runbook `../runbooks/hub-operation.md`.

## 3. Rights vocabulary

- Right: `anon`
  - Meaning: no authentication (rate-limited)
- Right: `user`
  - Meaning: valid browser session
- Right: `org:member`, `org:admin`
  - Meaning: active member / admin of the org in the path or body
- Right: `wg:read`, `wg:write`
  - Meaning: access to the workgroup (default workgroup: every member has write)
- Right: `task:read`, `task:write`
  - Meaning: `wg:read` / `wg:write` on the task's workgroup
- Right: `platform:inviter`
  - Meaning: platform role from the platform log
- Right: `platform:admin`
  - Meaning: platform admin: the platform role `operator` or `inviter` from the platform log (granted by the root and not revoked; the switch `open_platform_invites` grants nothing here)
- Right: `platform:operator`
  - Meaning: platform operator: the platform role `operator` from the platform log (granted by the root and not revoked); `inviter` is not enough
- Right: `community:moderator`
  - Meaning: community moderator, granted by the operator at the hub (`14-community.md` §4.4, ADR-069)
- Right: `device:any`
  - Meaning: valid device signature, device `active` or `pending_certification` (only `GET /v1/device/state`)
- Right: `device`
  - Meaning: valid device signature, device `active`
- Right: `device:wg`
  - Meaning: device assigned to the workgroup
- Right: `device:session`
  - Meaning: session runs on this device

## 4. Browser API (signed by the browser session key unless `anon`)

### 4.1 Configuration and identity

- Endpoint: `GET /v1/health`
  - Right: anon
  - Request → Response: → `{"ok":true,"version":…,"commit":…}` while the database answers (else `503 unavailable`).
    `commit` is the full SHA (40 lower-case hex) of the commit the running hub image was built from (`AGENT_HUB_COMMIT`, §2), or `"unknown"` when the image names none or a malformed one - never another value and never a reason for `503`.
    `version` is the package version and the same on every environment; which commit an environment runs after its release is read here (`runbooks/platform-release.md` §0).
    The commit is that of a public repository and also in the public `build-manifest.json` of the web build, so the anonymous answer reveals nothing secret (contracts/changes/HEALTH-COMMIT.md)
- Endpoint: `GET /v1/health/backup`
  - Right: anon
  - Request → Response: → `{"status":"ok"|"degraded","reasons":[…],"last_success_at":<time>|null,"last_dump_at":<time>|null,"generations_fit":<number>|null}`, the state of the daily backup of the hub database for an outside monitor (contracts/changes/HEALTH-BACKUP.md).
    The job `health.backup_state` of each hub process reads only the status file `agent_hub_backup.prom` that the backup script writes into `AGENT_HUB_BACKUP_STATUS_DIR` (§2), only a regular file, at most 64 KiB, every 15 seconds in a worker thread of the job runner, one run at a time, and stores its state in the process; no database access, and the hub sends nothing itself.
    The request only reads that stored state and never waits for the file, so it answers within the bound of ADR-1191 also while a read hangs.
    A hung read holds one worker thread of the event loop's shared default executor, which requests' `asyncio.to_thread` calls also use; the job's loop awaits it, so never more than one.
    `O_NONBLOCK` protects only the open against FIFOs and devices; a read on a dead mount can still block that one thread.
    A stored state is served for 60 seconds after its read ended, four job intervals, so a run that waits for a worker thread of that busy executor does not make the answer `unknown`.
    With no read ended in the last 60 seconds (a hung read, or the job not running) the answer is `unknown` with `status_unreadable`, never the older state, until the next read ends.
    That is the age of the last read, not the age of the backup (`last_success_too_old` below).
    The job's first run starts when the hub starts, before its first request is served; until that read has ended, a few milliseconds in the normal case, the answer is `unknown` with `status_unreadable`.
    `Cache-Control: public, max-age=<s>` gives the rest of the 60 seconds of the stored state (0 for `unknown` without one), so a shared cache serves no state later either.
    `failed`, `stale` and `unknown` are `503 backup_unhealthy` (§11), whose `detail` carries the same five fields with that `status`.
    `unknown`: no readable file (`status_unreadable`, also a value that is no whole number from 0 to 2^53 in decimal digits), no gauges of a full run (`no_run_recorded`), or a time of the file more than 1 hour after the hub's time, also one after the year 9999 (`clock_skew`).
    `failed`: the last full run failed (`last_run_failed`), or free plus prunable space less the reserve is below the estimate of the next dump (`no_space_for_dump`).
    `stale`: no complete backup, its time absent or 0 (`no_success_recorded`; a time after the year 9999 is `clock_skew` only), or the last one is older than 26 hours (`last_success_too_old`).
    `degraded`: fewer than 2 further full backups fit, or free plus prunable space less the reserve is below 0, also when the estimates are absent or 0 (`space_low`); `generations_fit` is that number, one decimal rounded down.
    `space_unknown`: free space, reserve, the estimate of the next full run (absent or 0) or of the next dump (absent; 0 is a figure) is missing, so the verdict that needs it is not given and the state stays `ok`.
    An absent prunable space never counts as 0, and the answer is then never `failed` for the space: free space less the reserve below 0 is `degraded` with `space_unknown` and `space_low` (`generations_fit` `null`).
    Otherwise it is judged against each estimate that is present: below the next dump or below 2 further full backups is `degraded` with `space_unknown` (`generations_fit` `null`); holding both is `ok` without a space reason, holding the one present `ok` with `space_unknown`.
    The worst reason wins, and the answers name no path, byte figure or host name.
    A monitor alerts on a status other than `200` and warns on a `200` whose body does not hold `"status":"ok"`: that is `degraded`, the backup still works but the backup disk must grow or old backups must go before the space runs out.
    Unset `AGENT_HUB_BACKUP_STATUS_DIR`: `404 not_found`
- Endpoint: `GET /v1/health/subscriptions`
  - Right: anon at the pipeline (no session, no signature), and in the route the dedicated read-only token: `Authorization: Bearer <token>` whose SHA-256 is `AGENT_HUB_HEALTH_SUBSCRIPTION_TOKEN_SHA256` (§2), compared in constant time; any other request is `401 unauthorized` (`WWW-Authenticate: Bearer`) before anything of the state is read.
  - Request → Response: → `{"status":"ok"|"waiting","checked_at":<time>,"waiting":<n>,"causes":[{"cause","blocker","count"}],"oldest_since":<time>|null}`, how many subscriptions of the one organization `AGENT_HUB_HEALTH_SUBSCRIPTION_ORG` (§2) wait for their owner's login or check, for the internal monitor that holds the token (contracts/changes/HEALTH-SUBSCRIPTIONS.md,
    `agent_hub.health.subscriptions`).
    The scope is only the subscription records the organization owns itself (ADR-1892), the records "My subscriptions" lists to its admins (`owner_requests` of `GET /v1/orgs/{org}/subscriptions`), so its admins can always clear the count.
    Never a member's record, also not one released to the organization's sessions, never the operator's token files, never a record of another organization.
    A subscription waits by the rule of the list "Waiting for your login or check" of "My subscriptions": a verified record whose need names a blocker.
    The answer holds counts and the hub's fixed words of cause and blocker only - no name, label, record ID, owner, device or organization ID.
    The protected page "My subscriptions" (`/subscriptions?waiting=1`) shows every admin of the organization, with the rights it always had, each case of the count.
    The job `health.subscription_state` computes it every 60 seconds and keeps it in the process; the request only reads that state (ADR-1191 §4); every answer carries `Cache-Control: no-store`.
    No state younger than 300 seconds: `503 unavailable`.
    The route takes no query parameter.
    Without `AGENT_HUB_HEALTH_SUBSCRIPTION_ORG` and `AGENT_HUB_HEALTH_SUBSCRIPTION_TOKEN_SHA256`: `404 not_found`; only one of them stops the start.
- Endpoint: `GET /v1/config`
  - Right: anon
  - Request → Response: → `{"rp_id","origin","platform_root_key","hub_key":{"id","public_key"},"version","limits":{…},"models":{"platform":[ids],"api_key":[ids],"subscription":[ids]},"defaults":{"platform":"deepseek/deepseek-v4.1-flash-1017"},"features":{"work_management":bool,"device_retirement":bool,"cost_monitoring":bool,"multi_agent":bool}}` (model allow-lists per access kind,
    from the hub config file `AGENT_HUB_MODEL_CATALOG`; runners use the same catalog file).
    `features` are the feature switches of the hub's environment (ADR-906 §11, contracts/changes/WM-01.md): the versioned file `src/agent_hub/features.json` names per feature one switch per environment, and the environment is that of the hub's public host by the rule of ADR-758 §1 (`dev-…` → `dev`, `stg-…` → `stg`, another DNS name → `prd`, a host that is no such name – `localhost`,
    the test suites – → `local`; `agent_hub.features.environment_of`, the twin of the runner's rule, both tested against `contracts/vectors/environment/hosts.json`).
    The hub reads the file at its start (a file out of form stops the start) and is the only switch: no setting of the environment, of a device or of a client changes it.
    The web client and the agent tool read it here (the tool with its signed request, inside a session through the relay; 11-agent-access.md).
    While a feature is off the hub's app is built without the routes of it (a route declares its feature, `HubRouter` `feature=`; `agent_hub.http.routing.served_routes`), so such a route does not exist: its path is `404 not_found` like any unknown one – for every method and whatever its query parameters (§1) –, or is answered by a later route that also matches it.
    The hub also refuses its fields in existing routes with `400 request_invalid` and the field's pointer, and leaves its fields out of its answers.
    Which environment has a feature on is the file's line and nowhere else: switching a feature on or off in an environment is a change of exactly that one line in a pull request (CONTRIBUTING.md, "Switching a feature on or off is a one-line change"), so this document names the switches, never their positions.
    `cost_monitoring` is the switch of the two routes of §4.11b (ADR-1010 §6).
    `ai_value` is the switch of the AI value overview of §4.11b (ADR-1164 §6).
    `urgency_quota_pause` is the switch of the urgency rule (ADR-1148 §9): while it is off the hub holds no session by urgency and its answers name no `urgency_hold` (§4.6) and no `urgency_holds` (§4.8).
    `start_net_free` is the switch of the start page of the web client that shows the net free figure of "DFX Workspace" and its course (contracts/changes/START-NET-FREE.md); no route of the hub is behind it.
    That start page also shows the numbers of the situations without a single task (06-web.md §4.0, ADR-1189 §9).
    `coordinator_check_triage` is the switch of the triage of red checks in the working mode `coordinator` (ADR-1467 §4); no route of the hub is behind it.
    `coordinator_review_carry` is the switch of the carry-over of Review 1 and Review 2 in the working mode `coordinator` (ADR-1468); no route of the hub is behind it.
    `coordinator_review1_scope` is the switch of the scoped Review 1 of a later round in the working mode `coordinator` (ADR-1476); no route of the hub is behind it.
    `coordinator_base_merge` is the switch of the prepared base merge in the working mode `coordinator` (ADR-1469); no route of the hub is behind it.
    `coordinator_light_on_push` is the switch of the light checks on push in the working mode `coordinator` (ADR-1478); no route of the hub is behind it.
    `pull_supervision` is the switch of the hub's supervision of unfinished pull request work (ADR-1490): while it is off the job `supervision.sweep` reads and writes nothing; the notices of the kind `supervision` it ordered before are still listed.
    A feature on for `local` and off for `prd` is off in production only through its DNS host (the decision of ADR-906 §11): a production hub's public URL names a DNS host with a zone (`agent_hub.config.parse_public_url` refuses an IP address as its host), never a single-label name such as `localhost`, the one kind of host that reads as `local`.
    Absent from a hub before the switches, which every client reads as off
- Endpoint: `GET /v1/public/vm-offers` **(rule E-84 point 8, ADR-1085 D14)**
  - Right: anon
  - Request → Response: `?agent_ram_gib=&agents=` (both or none) → `{vm_class:"M6",currency:"USD",per_package_hour_usd,vm_billing_granularity:"millisecond",charged,price_list_valid_from,mac_per_hour_usd,mac_minimum_hours,mac_minimum_charge_usd,mac_booking,offers,estimate?}` (`agent_hub.offers.routes`).
    `offers` are `[{cores,memory_gib,disk_gib,price_per_hour_usd}]`; `estimate` is `{packages_per_agent,cores,memory_gib,disk_gib,packages_total,cost_per_hour_usd,cost_per_day_usd,cost_per_month_usd,hours_per_month:730}`.
    The five offers of class M6, the only class sold (owner decision of 2026-12-14): the offered sizes 1, 2, 4, 8 and 12 cores (`sizes` of `contracts/vm/packages.json`); class M5 never appears.
    Every offer states 2 GiB RAM per core, the offer of 12 cores 24 GiB: all the VM memory of the device for 12 cores (owner decision of 2026-12-14) is not built yet and comes to the route with that follow-up (ADR-1085 "What stays open"); its price stays 12 packages and its disk 180 GiB.
    The figures are those of the price list in force when it names `per_package_hour` (`charged` true, `price_list_valid_from` its start), else those of the price list of 2026-12-14 (`12-billing.md` §2; `charged` false and `price_list_valid_from` null while billing is off).
    The Mac hour is `mac_packages` × `per_package_hour` and its minimum charge `mac_minimum_hours` × that hour, both derived; a VM is charged by its held milliseconds (`vm_billing_granularity`).
    `mac_booking` is whether the hub switch `mac_booking` is on (rule E-86, ADR-1106): only then a Mac is booked by the workgroup and moves between its agents; while it is off a Mac is held by a task or session (ADR-325).
    While it is on, `mac_minimum_hours` is the minimum of one booking, which the hub charges once when the booking starts: the price list's `mac_minimum_hours`, never fewer than the 24 hours of the macOS licence, also while the list names none ([ADR-1106](../adr/1106-whole-mac-mini-booked-24-hours-per-workgroup.md) §1 and §4, `agent_hub.billing.mac.minimum_hours`).
    While it is off, `mac_minimum_hours` is the price list's (0 when it names none), which the hub charges once per assignment (`12-billing.md` §2, `agent_hub.billing.outbox.mac_minimum`).
    The public page shows the minimum whenever `mac_minimum_hours` is above 0.
    The estimate of the calculator, not a request, puts each agent in a VM of its own: `requested_packages` is the smallest N with 2N GiB ≥ `agent_ram_gib` (1 to 24), `packages_per_agent` the next offered size of at least N (`rounded_up` when larger).
    It names that VM's cores, RAM and disk and counts `agents` (1 to 1000) of them per hour, day (24 h) and month (730 h).
    One parameter without the other or a value outside its range is `400 request_invalid` with the pointer of the parameter.
    The hub computes every figure; the page shows them (rule E-58).
- Endpoint: `POST /v1/invites/lookup`
  - Right: anon
  - Request → Response: `{invite_id, lookup_sig?}` → `{kind,scope,org_id?,expires_at,registered:bool,package_ct?,log_head?,log?:[entries]}` (org invitations return the full membership log up to the head so that the invitee – user or device – can verify it before it is a member);
    `lookup_sig = Ed25519_{sk_inv}(P‖"invite-lookup\0"‖invite_id)` is the proof of the code (04-crypto.md §3): required for an org invitation (verified under the `pk_inv` of its `invite` entry, as at registration, ADR-043), checked when sent for a platform invitation; unknown/used/revoked/expired, and a missing or wrong proof → `404 invite_unknown` (one code for all, no oracle);
    order of updates: the hub first, so a runner or `agent-platform` tool from before the proof is answered for platform invitations only and must be updated before it enrolls in or joins an org (`runbooks/hub-operation.md` §1, `contracts/changes/LOOKUP-PROOF.md`)
- Endpoint: `POST /v1/passkeys/register/begin`
  - Right: anon (+invite) or user (`add:true`)
  - Request → Response: `{invite_id}` (refused with `invite_unknown` if the invitation is used, revoked, expired, already has a `registered_user` or has no known `pk_inv`;
    the binding happens at `finish` with `inv_sig`, ADR-043) or `{add:true,assertion:{ceremony_id,credential_id,authenticator_data,client_data_json,signature}}` (a further passkey:
    `assertion` of an active own passkey over a `POST /v1/me/recovery/begin` challenge, checked as for the recovery-code replacement – a foreign, used or expired ceremony `400 ceremony_invalid`, a credential that is no active own passkey `credential_invalid`, the assertion like a login, counter included; without it `403 forbidden`;
    the finished add notifies the user, `passkey_added`) → `{ceremony_id,user_id,options}` (`PublicKeyCredentialCreationOptions` JSON: rp, user id = `user_id` bytes, challenge, `pubKeyCredParams` `[{type:"public-key",alg:-7}]` only (ES256/P-256, the only algorithm the reused `agent_core.passkey` verification accepts), `authenticatorSelection{residentKey:"required",userVerification:"required"}`,
    `extensions.prf.eval.first`, timeout 300000)
- Endpoint: `POST /v1/passkeys/register/finish`
  - Right: anon / user
  - Request → Response: `{ceremony_id,credential:{id,clientDataJSON,attestationObject,transports},identity:{kem_pub,sig_pub}` (first passkey only)`,recovery:{recovery_id,bundle_ct}` (first passkey only)`,cred_wrap:{epoch:1,wrap,sig}` (first passkey only: self-wrap of the user's `CK_1`, signed by the new identity)`,inv_sig` (first passkey only:
    proof of the invitation code, `04-crypto.md` §5.1, ADR-043; wrong → `401 signature_invalid`, the ceremony is consumed)`}` → `{user_id,credential_id}`.
    Verification by `agent_core.passkey.webauthn.verify_registration` + `check_client_data`; the stored public key is the 65-byte uncompressed P-256 point.
    First passkey: the hub creates `scope_epoch(cred,user,1)` + the wrap and sets `invite.registered_user`; a registration that is not followed by `accept` (org invitation) or `POST /v1/orgs {private:true}` (platform invitation) within 24 h is deleted by a hub job (its rows are kept in `row_history`, E-66) and the invitation becomes usable again (until it expires).
- Endpoint: `POST /v1/passkeys/login/begin`
  - Right: anon
  - Request → Response: `{pairing_id?}` → `{ceremony_id,hub_value,options}` (allowCredentials empty; UV required; `pairing_id`: the login confirms that agent pairing, `11-agent-access.md` §5)
- Endpoint: `POST /v1/passkeys/login/finish`
  - Right: anon
  - Request → Response: `{ceremony_id,certificate:{statement,credential_id,authenticator_data,client_data_json,signature}}` → `{user_id,key_id,expires_at,bundle_ct?,prf_expected:bool}`; verification by `certificate.verify_certificate` + `check_counter`
- Endpoint: `POST /v1/recovery/begin`
  - Right: anon
  - Request → Response: `{recovery_id}` → `{user_id,bundle_ct,challenge}`
- Endpoint: `POST /v1/recovery/finish`
  - Right: anon
  - Request → Response: `{user_id,challenge,proof}` → `{ceremony_id,options}` (registration of a new passkey; continue with `register/finish`, then login).
    A `recovery` ceremony carrying `hub_value` (the proof ceremony of `recovery/begin`) is refused by `register/finish` with `400 ceremony_invalid` before it is consumed (KOR-01, A-14).
    With `agent` (an account without a passkey, KOR-62): `proof` over the recover text and the new agent becomes the main orchestrator → `{user_id,agent_id}` (`11-agent-access.md` §4, §5.5)
- Endpoint: `POST /v1/session/end`
  - Right: user
  - Request → Response: `{}` → `{}`
- Endpoint: `POST /v1/session/renew`
  - Right: user
  - Request → Response: `{}` → `{key_id,expires_at}`; signed by the still valid session key, renews **that** session: `expires_at` = hub clock + 30 days (never earlier than before); key, statement and `created_at` stay; signed by an agent key (it does not expire) → `{key_id,expires_at:null}`, nothing changes; audited `auth.session_renew` (detail `key_id`).
    Rule E-40, [ADR-102](../adr/102-stay-signed-in.md)
- Endpoint: `GET /v1/me`
  - Right: user
  - Request → Response: → `{user_id,identity:{kem_pub,sig_pub},settings,orgs:[{org_id,role,private,default_wg,log_head:{seq,hash}}],platform_roles,unread_notifications,passkeys:[{credential_id,created_at,last_used_at,prf_seen}],cred_holders:{epoch,devices},access_decisions:{pending,oldest_requested_at,failed}}`
  - `cred_holders`: the devices holding a wrap of the user's current `CK` epoch (KOR-04).
  - `cred_holders` names IDs only.
  - `access_decisions`: the model access decisions concerning the user's live sessions that the hub makes right after the answers of the changes and has not made yet, the time of the oldest one's change and how many failed and wait for their next try (ADR-1191 section 4, `agent_hub.models.pending`)
  - `access_decisions.platform`: only for a user with a platform role, the same of the decisions after the readings of the platform's token files
- Endpoint: `GET /v1/me/bundles/recovery`
  - Right: user
  - Request → Response: → `{bundle_ct}`; unlock without PRF (unlocking does not rotate the code; replacing it: `PUT /v1/me/bundles/recovery`)
- Endpoint: `POST /v1/me/recovery/begin`
  - Right: user
  - Request → Response: `{}` → `{ceremony_id,challenge,options}` (ceremony `recovery_rotate`, 300 s, one attempt; `options` as for login; KOR-01); its assertion authorises one recovery-code replacement, one `register/begin {add:true}`, one `POST /v1/me/approval-passkeys/register/begin` (section 4.1b) or one step confirmation (below)
- Endpoint: `GET /v1/me/step-confirmations`
  - Right: user (feature `step_confirmation`, ADR-1750 gap G1)
  - Request → Response: → `{confirmations:[{confirmation_id,agent_id,method,route,target,created_at,expires_at,fields}],cut}`: the caller's open confirmations of steps of the person, newest first, at most 50, each with the decisive fields of its body (`fields`, with the defaults the handler fills in); the web client and every agent of the user read it
- Endpoint: `POST /v1/me/step-confirmations/{confirmation_id}/confirm`
  - Right: user, a browser session only (an entry of `agents.scope.EXCEPTIONS`)
  - Request → Response: `{assertion}` (a fresh assertion over the challenge of `POST /v1/me/recovery/begin`, checked as for `register/begin {add:true}`) → the confirmation with `outcome` `confirmed`; another user's or an unknown one `404 not_found`, a decided or expired one `409 conflict`
- Endpoint: `POST /v1/me/step-confirmations/{confirmation_id}/decline`
  - Right: user
  - Request → Response: `{}` → the confirmation with `outcome` `declined`; the gate refuses its request `403 forbidden` (`confirmation_declined`) until it expires
  - Notes: while the feature is on, an active agent of an account with a passkey gets `403 confirmation_required` `{confirmation_id, expires_at}` on a step of `agents.scope.ORCHESTRATOR_EXCEPTIONS` and on a trust entry of `POST /v1/orgs/{org}/log` until the person confirmed exactly that request (method, path with query, SHA-256 of the body), which then passes once within five minutes
- Endpoint: `PUT /v1/me/bundles/{slot}`
  - Right: user
  - Request → Response: `{bundle_ct}` → `{}`; slot must be `passkey:<own credential>` or `recovery` (recovery replace requires `{new_recovery_id}` and either `assertion{ceremony_id,credential_id,authenticator_data,client_data_json,signature}` – an active own passkey over a `recovery_rotate` challenge, checked like a login, counter included – or, without it,
    once after a finished recovery whose registration added a passkey, by a browser session signed in with that passkey (else `403 forbidden`); a foreign, used or expired ceremony is `400 ceremony_invalid`, a credential that is no active own passkey `credential_invalid`; audited `auth.recovery {step:"rotate"}`; KOR-01, `04-crypto.md` §5.5)
- Endpoint: `DELETE /v1/passkeys/{credential_id}`
  - Right: user
  - Request → Response: → `{}`; refuses last passkey (`last_passkey`)
- Endpoint: `DELETE /v1/me/registration`
  - Right: user
  - Request → Response: → `{}`; withdraws the signed-in user's **unfinished** registration (invitation unused, no org membership, no platform role, no task):
    deletes everything the user stored, as the 24 h orphan job does (the rows stay in `row_history` without their sealed key material, and the plaintext mirror row of a `telegram_bot` record in `hub.telegram_bot_use` stays, marked removed, ADR-706, E-66), and frees the invitation at once; otherwise `403 forbidden`.
    Audited `invite.release` (actor `user`).
    Used when the new passkey gives no PRF output (KOR-22, ADR-055)
- Endpoint: `PUT /v1/me/settings`
  - Right: user
  - Request → Response: `{model_access,model_id,locale,fallback?:{own_to_dfx,operator_to_platform},theme?,subagent_model_id?}` → settings; without `fallback` the stored fallback settings stay; `settings` (also in `GET /v1/me`) always carries `fallback` (defaults `own_to_dfx: false`, `operator_to_platform: true`;
    KOR-50, [ADR-081](../adr/081-model-access-fallback-and-dfx-access-on-own-hardware.md) §1).
    `theme` (`system` | `light` | `dark`; WM-04, [ADR-906](../adr/906-work-management.md) §10) is the theme the person chose for the web client, `system` – follow the device – being the value of a person who chose nothing: without it the stored theme stays, and `settings` (also in `GET /v1/me`) and the audit row `settings.put` always carry it.
    The theme is the one setting of work management that the feature switch `work_management` (ADR-906 §11) does not hold back (owner decision of 2026-12-18): the hub takes and answers it whether the feature is on or off; the other fields of work management stay behind the switch.
    **(ADR-906 §9, WM-16a)** While the feature `work_management` is on, `settings` also carries `work_notifications`, the person's preference per notification kind of work management (§4.9): one boolean per preference key (`assigned`, `status`, `changed`, `mentioned`; a later package adds the key of its kind), true unless the person switched it off;
    stored centrally (rule E-50, `hub.user_settings.work_notifications`).
    The PUT takes it optionally (`work_notifications?:{<key>:bool}`, at least one key): the named keys are set, the others stay, and a request without the field keeps every preference;
    a key the hub does not know and an empty object are `400 request_invalid` at `/work_notifications`, and while the feature is off the field is refused exactly like a field the PUT does not take (the same status, body and pointers); the audit row `settings.put` names each preference the request changed (`notify_<key>`).
    `subagent_model_id` ([ADR-1032](../adr/1032-a-personal-model-for-subagents.md)) is the model of the person's subagents - a child session of `subagent.request` of a task the person owns that names no model itself runs it, as a required model, before the task's model and the person's default (§8.3); `model_id` stays the model of the main agent.
    It is not read for a task handled by `orchestrator`, whose subagents keep the models of ADR-1012 §4.
    A model sets it - checked exactly like `model_id` of the same request, else `400 params_invalid` with the pointer `/subagent_model_id` -, `null` clears it (like the main agent, the default), and without the field the stored value stays.
    `settings` (also in `GET /v1/me`) carries it only while one is set, the answer of this request and the audit row `settings.put` also whenever the request named it (`null` for a cleared one); it changes no existing session
- Endpoint: `GET /v1/me/devices`
  - Right: user
  - Request → Response: → devices eligible for device requests of this user (assigned to a wg in which the user is a member), with presence, announced `features` and the purposes each `can` serve (computed by the hub:
    `github_sign_in` – `github.device_flow` or `github.operator`, or an older runner without `github.ways` –, `github_oauth_app`, `subscription_login` – `subscriptions` –, `subscription_parallel` – also `subscriptions.parallel` –, `subscription_screen` – also `vnc`; none of the three while the device announced `login.cli_missing`, its login program is missing –,
    `program_login` – `login.program`: the runner runs the second agent program's login `program.login`, its login command is there).
    `?purpose=request|credential_check|github_sign_in|github_oauth_app|subscription_login|subscription_parallel|subscription_screen|program_login[&org=][&wg=][&task=]`: the rows in the hub's order for the purpose – the device of the task's main session first, then those that serve it (`request` and `credential_check` – `credential.check`, `mailbox.check` –: every device;
    every other purpose: the devices that serve it), online ones, those assigned to `wg`, by device ID; `org` keeps that organization's rows –, each with `in_wg` while `wg` is given, and `preferred`: the first that serves the purpose and is online, else null (no device serves the state of a pull request: the hub keeps it, ADR-1137, ADR-1316).
    `program_login` with `org` is the login of the organization's subscription of the second program (`agent-platform program login --org`, ADR-1882 amendment of 2026-12-21) and is a subscription purpose here.
    **(ADR-1892)** For `subscription_login`, `subscription_parallel`, `subscription_screen` or `program_login` with `org` of which the caller is an active admin, while the switch `org_subscriptions` is on,
    the rows of that organization are the devices that hold its credential key now (`eligibility.ORG_KEY_HOLDER`), for `program_login` too (ADR-1882 amendment of 2026-12-23: every device that holds the organization's credential key, as for `claude login` of the organization), with `can`, presence and the runner-version rule as for every row.
    These are the devices a login or mailbox check of the organization's subscription goes to, also for an admin admitted without consent (ADR-060) or without own access to the device's workgroup.
    Without `org`, for every other purpose and for a caller that is no active admin the rows stay those of the caller's own `CK`.
    For every purpose but `request` a central executor that takes device requests (§4.16a, feature `central.requests`) and serves the purpose online takes the place of a platform device: it becomes `preferred` and comes first, also where none was preferred;
    a device of an organization that would be preferred keeps its place (ADR-538 §6, D-538-1).
    One rule for the web client and the agent tool (rule E-58); they keep only their check of the device's keys against the verified logs.
    `400 request_invalid` for a malformed query, `org`/`wg`/`task` without `purpose`; `404 not_found` for a task the user cannot read
- Endpoint: `GET /v1/me/quotas`
  - Right: user
  - Request → Response: → `quota_snapshot` rows of the user; no rows = "not available" (never polled, or the polling device reported `unavailable`)
- Endpoint: `GET /v1/users/{user}/identity` **(ADR-060)**
  - Right: user
  - Request → Response: → `user_identity {user_id,pub,platform_seq,id_sig,account_code}`: the public identity of an active account with its anchor in the platform log; clients verify it (`04-crypto.md` §4.8, §5.13); `404 identity_unproven` for an unknown, disabled or unanchored account
- Endpoint: `GET /v1/users/lookup` **(ADR-060)**
  - Right: user
  - Request → Response: `?code=` (account code as typed; `400 account_code_invalid`) → `user_identity` of the account with this code, else `404 identity_unproven`; no search by name
- Endpoint: `GET /v1/me/invitees` **(ADR-060)**
  - Right: user
  - Request → Response: → `{invitees:[{user_id,invite_id,registered_at,identity:user_identity|null}]}`: accounts registered through the caller's own platform invitations, newest first
- Endpoint: `GET /v1/me/host` / `PUT /v1/me/host` **(ADR-904 stage S4a)**
  - Right: user
  - Request → Response: → / `{enabled}` → `{enabled, seen_at, online, releases:[{wg_id, org_id, enabled, set_at}]}`: the caller's laptop bridge as the hub holds it - the switch, the bridge's last poll, `online` (the hub's rule: switched on and polled within `hostbridge.service.ONLINE`) and its releases to workgroups, newest first.
    Only the user's personal agent switches (`403 forbidden`, `detail.reason` `agent_only` for a browser, `personal_agent_only` for the agent of a platform session, stage S4b; `agent-platform host on|off`); off ends every open request of the user at once (reason `off`); audit `host.switch {enabled}`, read audit `read.me.host`
- Endpoint: `POST /v1/me/host/poll` **(ADR-904 stage S4a)**
  - Right: user (the user's personal agent, else `403 agent_only`, or `403 personal_agent_only` for the agent of a platform session, stage S4b)
  - Request → Response: `{relay: true}` → `{enabled, request}`: the bridge's long poll, held up to 20 s (`hostbridge.routes.HOLD`): it marks the bridge seen and hands over the oldest waiting request of the user `{operation_id, attempt, type, org_id, wg_id, task_id, session_id, device_id, created_at, params}` - `params` the whole parameters the session's device sealed for it (kind `host.params`),
    handed over from the hub's memory and never stored (owner decision of 2026-12-12, `hostbridge.relay`); the bridge opens them as the session device's and runs them only when their stored form (§10 "Stored forms") is the `params` of the session's sealed `operation.params` event - or `null`;
    a poll without `relay` (a bridge older than that rule, which would read the stored form) gets no request, and a waiting one ends `outdated`; a request whose parameters the hub no longer holds (a restart) ends `params_lost` (nothing ran); first the user's requests whose time ran out end (`host_offline` not taken by its time, `timeout` taken and not answered within 900 s;
    also requests the device abandoned, so none blocks the bridge or the limit); a request whose operation is no longer open, whose session ended or whose task closed ends `closed`, one whose workgroup no longer passes the release or the owner-only rule `released` - each audited, never handed over; audit `host.use` (outcome `taken`); `enabled` false: the bridge is switched off
    This long poll, held up to 20 s, is an open call under rule [E-87](../KONZEPT.md#e-87) until the owner decides ([ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) sections 5 and 6).
- Endpoint: `POST /v1/me/host/answer` **(ADR-904 stage S4a)**
  - Right: user (the user's personal agent, else `403 agent_only`, or `403 personal_agent_only` for the agent of a platform session, stage S4b)
  - Request → Response: `{operation_id, attempt, answer | reason}` → `{recorded}`: exactly one of the sealed answer (the event format of `04-crypto.md` §4.3, kind `host.answer`, the request's organization, workgroup, task, session and operation as `ref`, under the workgroup key and signed by the agent; else `400 request_invalid`;
    held only in the hub's memory until the device's next ask takes it, never stored - `hub.host_request.sealed` is no longer written, owner decision of 2026-12-12) and a reason of the closed list (`denied`, `refused_tool`, `unverified`, `invalid`, `not_found`, `no_permission`, `too_large`, `failed`, `hub_error` - the parameters could not be read from the hub, `upstream_error`;
    `no_browser` - the owner's Chrome has no developer connection open for the bridge, `upstream_error`, stage S4b; no laptop text passes the hub); `recorded: false` for a request that ended meanwhile or that another agent took; `404` for an unknown one; audit `host.use` with the outcome and the duration

### 4.1a Sign-in methods **(new, ADR-563, rule E-55; names and shapes, the schemas follow with AUTH-03 … AUTH-06)**

Every endpoint below serves the web client and the agent tool alike; `user` includes a session of any method and a
request signed by an access key (`key.<hex>`).
Formats and steps: `04-crypto.md` §4.16–§4.18 and §5.14.
"Fresh proof"
= a login of at most 300 s ago or `proof` of `POST /v1/me/proof/begin` (`04-crypto.md` §5.14.5).

- Endpoint: `POST /v1/password/register/begin`
  - Right: anon (+invite)
  - Request → Response: `{invite_id,handle,request}` → `{ceremony_id,user_id,challenge,response}`; invitation as for `passkeys/register/begin`; `handle_invalid`
- Endpoint: `POST /v1/password/register/finish`
  - Right: anon
  - Request → Response: `{ceremony_id,record,identity,recovery,cred_wrap,inv_sig,method:{id,bundle_ct,method_sig}}` → `{user_id,method_id}`; sends the verification mail; orphan rule of `passkeys/register/finish`
- Endpoint: `POST /v1/password/login/begin`
  - Right: anon (limits of §1)
  - Request → Response: `{handle,ke1}` → `{ceremony_id,ke2}`; a fake `ke2` for an unknown or unverified handle
- Endpoint: `POST /v1/password/login/finish`
  - Right: anon
  - Request → Response: `{ceremony_id,ke3,session_pub,bind}` → `{user_id,key_id,expires_at,bundle_ct}`; wrong `ke3` or `bind` → `401 login_failed`
- Endpoint: `POST /v1/email/verify`
  - Right: anon
  - Request → Response: `{method_id,code}` → `{}`; `409 handle_taken`, `400 code_invalid` (5 wrong codes void it)
- Endpoint: `POST /v1/email/resend`
  - Right: anon
  - Request → Response: `{method_id}` → `{}` (at most 3 per hour per method)
- Endpoint: `POST /v1/keys/register`
  - Right: anon (+invite)
  - Request → Response: `{invite_id,user_id,identity,recovery,cred_wrap,key:{id,pub,bundle_ct},proof:{inv_sig,id_sig,key_sig},method_sig}` → `{user_id,method_id}`; replaces `POST /v1/agent-accounts` (`11-agent-access.md` §4; deprecated for one release, then `410 gone`)
- Endpoint: `POST /v1/keys/login/begin`
  - Right: anon
  - Request → Response: `{key_id}` → `{ceremony_id,challenge}` (also for an unknown key)
- Endpoint: `POST /v1/keys/login/finish`
  - Right: anon
  - Request → Response: `{ceremony_id,session_pub,sig}` → `{user_id,key_id,expires_at,bundle_ct}`; `401 signature_invalid`
- Endpoint: `POST /v1/passphrase/register/begin` / `…/finish`
  - Right: user (a session of the account, identity unlocked)
  - Request → Response: `{credential_id,request}` → `{ceremony_id,response}` / `{ceremony_id,record,bundle_ct,method_sig,proof?}` → `{}` (fresh proof unless at registration)
- Endpoint: `POST /v1/passphrase/unlock/begin` / `…/finish`
  - Right: user (the session this passkey created)
  - Request → Response: `{credential_id,ke1}` → `{ceremony_id,ke2}` / `{ceremony_id,ke3}` → `{bundle_ct}`; limits of §1
- Endpoint: `POST /v1/me/proof/begin`
  - Right: user
  - Request → Response: `{method_id,ke1?}` → `{ceremony_id,challenge,options?,ke2?}`; generalises `POST /v1/me/recovery/begin` (KOR-01), which stays as its alias for one release; with `ke1` it counts against the password limits of §1
- Endpoint: `POST /v1/me/methods/password/begin` / `…/finish`
  - Right: user, fresh proof
  - Request → Response: `{handle,request,method_id?}` → `{ceremony_id,response}` / `{ceremony_id,record,method:{id,bundle_ct,method_sig},proof?}` → `{method_id}` (adds a password; with the `method_id` of the account's password a new handle, held pending until it is verified, `04-crypto.md` §5.14.3)
- Endpoint: `POST /v1/me/methods/key`
  - Right: user, fresh proof
  - Request → Response: `{key:{id,pub,bundle_ct},method_sig,pop,proof?}` → `{method_id}`
- Endpoint: `DELETE /v1/me/methods/{method_id}`
  - Right: user, fresh proof
  - Request → Response: `{proof?}` (this route takes a JSON body) → `{}`; `409 last_method` for the last sign-in method (generalises `last_passkey`; a password counts only with a verified handle)
- Endpoint: `GET /v1/me/bundles/{slot}`
  - Right: user
  - Request → Response: → `{bundle_ct}` of an own slot of the calling method or of `recovery` (generalises `GET /v1/me/bundles/recovery`)

A fresh proof travels as the field `proof` of the request body it authorises (`04-crypto.md` §5.14.5).
Changed with these packages (each reuses the existing endpoint): `GET /v1/me` gains `methods`
(`[{method_id,kind,created_at,last_used_at,slot,material_hash,bundle_hash,method_sig,handle?,verified?,prf_seen?,passphrase?:{slot,material_hash,bundle_hash,method_sig},fingerprint?}]`:
`slot`, the two hashes and `method_sig` are the fields of the method-add text, so a client verifies every signature
without reading other methods' slots; a passkey with a passphrase carries the same four fields of its `passphrase:`
slot in `passphrase`; `passkeys` stays for one release); `PUT /v1/me/bundles/{slot}` takes every slot
of `04-crypto.md` §4.1 as `{bundle_ct,method_sig?,proof?}` and requires a fresh proof (AUTH-03) and `method_sig`
(timing below); `POST /v1/passkeys/register/finish` takes `method_id` (and `recovery.method_sig` for a first
passkey; the passkey's own `method_sig` travels with the `PUT` of its slot, or for a passkey without PRF with
`passphrase/register/finish`, `04-crypto.md` §4.18); `method_sig` is required on every write path of the new methods from
AUTH-03 and on the legacy passkey and recovery paths from AUTH-07 (`409 client_outdated` then; `04-crypto.md` §4.18);
`POST /v1/recovery/finish` takes an optional `session_pub` and then answers `{key_id,expires_at}` of a recovery
session – no method (`method_id` null, origin `recovery`), not renewable, ending after 300 s or with the first method
it adds, limited to `GET /v1/me`, `GET /v1/me/bundles/recovery`, the method-add endpoints, `passkeys/register/*` and
`PUT /v1/me/bundles/recovery` (`04-crypto.md` §5.14.6); every other session row names its method (`method_id`) instead
of requiring a passkey; `DELETE /v1/me/registration` is no longer used for a passkey without PRF (AUTH-06).
New error codes,
added to §11 and the contracts with their packages: `login_failed`, `handle_invalid`, `handle_taken`, `code_invalid`,
`last_method`, `fresh_proof_required`, `key_file_invalid` (client only).
New audit actions: `auth.method_add`,
`auth.method_remove`, `auth.email_verify`; `auth.register` and `auth.login` carry the method kind and, for a passkey,
`decryption: prf|passphrase`.

### 4.1b Approval passkeys **(new, ADR-849 section 5)**

An approval passkey is a dedicated ES256 credential whose WebAuthn assertion a deploy device verifies itself as an OpenSSH `webauthn-sk-ecdsa-sha2-nistp256@openssh.com` signature (ADR-849 section 1).
It lives in `approval_passkey`, apart from the sign-in passkeys, so the sign-in, a fresh proof and the identity bundle never know it (the sign-in and a fresh proof answer `credential_invalid`, a bundle slot `passkey:<credential>` of it `403 forbidden`).
A user holds at most 20 active ones; the hub stores no name for a key, the authenticator keeps the name the browser gives it.

- Endpoint: `GET /v1/me/approval-passkeys`
  - Right: user
  - Request → Response: → `{rp_id,approval_passkeys:[{credential_id,public_key,created_at}]}`, the active ones oldest first; `public_key` is the 65-byte point (b64u), from which the browser builds the allowed-signers line and the fingerprint
- Endpoint: `POST /v1/me/approval-passkeys/register/begin`
  - Right: user
  - Request → Response: `{assertion}` (a fresh assertion of an active sign-in passkey over the challenge of `POST /v1/me/recovery/begin`, as for `passkeys/register/begin {add:true}`) → `{ceremony_id,options}`
  - Options: ES256 only, a resident key and user verification required, a user handle of its own, the purpose as name, no extension; they exclude the caller's active approval passkeys, never the sign-in passkeys, so the authenticator that holds one can hold an approval passkey too
- Endpoint: `POST /v1/me/approval-passkeys/register/finish`
  - Right: user (the ceremony's)
  - Request → Response: `{ceremony_id,credential}` → `{credential_id}`; the attestation is checked as for a sign-in passkey, an extension output is `credential_invalid`, a 21st active one `413 quota_exceeded`, a caller released or disabled meanwhile `400 ceremony_invalid` (nothing stored, as the sign-in registration)
- Endpoint: `DELETE /v1/me/approval-passkeys/{credential_id}`
  - Right: user
  - Request → Response: → `{}`; sets `retired_at` and deletes nothing; an unknown, foreign or retired one is `404 not_found`

Audit: `auth.recovery {step: passkey_add}` for the proof, `auth.passkey_add` and `auth.passkey_remove` with `purpose: approval`, `read.me.approval_passkeys`.
The platform never writes an allowed-signers list: a retired key's line is removed from every device by hand.

### 4.2 Invitations

- Endpoint: `POST /v1/orgs/{org}/invites`
  - Right: org:admin
  - Request → Response: `{entry` (log `invite` entry)`,package_ct}` → `{invite_id,seq}` (atomic with the log append)
- Endpoint: `GET /v1/orgs/{org}/invites`
  - Right: org:admin
  - Request → Response: `?before=&limit=` (optional, §1 Pagination) → open and recent invites (state `open|used|revoked|expired`, `registered`, `opened_at`: first answered lookup from the audit or null, KOR-36; `registered_user`: the account that registered with it or null, ADR-073;
    `status`: where it stands for the inviter, computed by the hub – `revoked` > `expired` (an accepted one too, past its expiry) > `accepted` > `settled` (the registered account is an active member now) > `registered` > `opened` > `open` –, and `accepted_by`: the principal its accept admitted (`accepted`) or the registered account (`settled`), else null;
    the web client and the agent tool show `status` and only check it against their verified log: `accepted` needs the log's `accept`, an open status an invitation the log has neither revoked nor accepted, `settled` an `accepted_by` that is an active user member of the log; other rows are left out), newest first; without paging at most 1 000 (`truncated`)
- Endpoint: `POST /v1/orgs/{org}/invites/{id}/revoke`
  - Right: org:admin
  - Request → Response: `{entry` (`invite_revoke`)`}` → `{seq}`
- Endpoint: `POST /v1/platform/invites`
  - Right: platform:inviter (the role, or every user while the root-signed switch `open_platform_invites` is on, ADR-079)
  - Request → Response: `{invite_id,kind:"user",hours,pk_inv}` (`hours` 1–720; the hub sets the expiry = its clock + `hours`; the absolute `expires_at` of older clients instead of `hours` is still taken, exactly one of them, else `400 request_invalid` with the pointer `/hours`) → `{expires_at}` (an identical repeat answers the stored expiry; code never sent;
    `pk_inv` not an Ed25519 public key → `400 params_invalid`; the same ID with other values → `409 id_conflict`; ADR-043)
- Endpoint: `GET /v1/platform/invites` / `POST /v1/platform/invites/{id}/revoke`
  - Right: platform:inviter
  - Request → Response: list (`?before=&limit=` optional, §1 Pagination; without paging at most 1 000, `truncated`) / revoke (a user without the role, allowed by the switch: only its own invitations; another's is `404 not_found`)

### 4.3 Organizations, membership log, wraps

- Endpoint: `POST /v1/orgs`
  - Right: user
  - Request → Response: `{genesis` entry`,wraps[],events[]` (`org.profile`, `wg.profile`, `member.profile`)`,platform_invite_id?,session_vm_cpus}` → `{org_id,default_wg}`.
    `session_vm_cpus` is the size of the default workgroup's session VM in packages of 1 CPU core and 2 GiB RAM (`13-work-vm.md` §2), stored in the same transaction; missing, outside 1 to 12 or a size name is `400 vm_size_invalid` (§11) before anything is stored, and a repetition keeps the stored size.
    `genesis.private:true` REQUIRES `platform_invite_id` = an unused platform invitation whose `registered_user` is the caller (`platform_invite_required`); it is consumed in the same transaction and the org gets `platform_access=true` (one private org per platform invitation).
    Non-private orgs may be created by any user; they get `platform_access=false` until a root-signed `org_platform_access` entry (ADR-026), or `true` while the root-signed switch `open_platform_access` is on and no such entry excludes them (ADR-079); an own-identity agent creates its user's org with itself as the `agent` member of the genesis (`by`/`pub`/`created_by` stay the user's, ADR-082).
- Endpoint: `GET /v1/orgs/{org}`
  - Right: org:member
  - Request → Response: → `{org_id,private,default_wg,log_head,workgroups:[{wg_id,is_default,archived,my_access,devices:[device_id],epoch}],members:[{principal_id,kind,role,joined_seq}],rotation_pending}`
- Endpoint: `GET /v1/orgs/{org}/log`
  - Right: org:member
  - Request → Response: `?after=` → `{entries:[{seq,entry}],head}`
- Endpoint: `GET /v1/orgs/{org}/access`
  - Right: org:admin
  - Rights check: in the same snapshot as every read (a member who lost the role or left meanwhile gets `404 not_found`); read log `read.org.access`; ADR-1811
  - Request → Response: `?after=&limit=` (optional; `after` the user ID of the last member of the previous page, `limit` 1 to 200, default 100) →
    `{org_id,as_of,totals,counting,members:[…],next_after}`, `totals` = `{as_of,accounts:{total,admins,members},access:{permanent,passkeys,agents,sessions},inactive:{passkeys,agents},devices:{org,platform}}`
  - Totals: counted by the hub's job `orgs.access_totals` in steps of at most 200 members, never in the request (`agent_hub.orgs.access_totals`); the first page (no `after`) asks for them and carries the stored ones with the time of their count, null before the first count, and `counting` while a count runs or is due; a later page carries `totals` null and `counting` false.
  - Counting: every enabled current user member once, also without any access; `permanent` = sign-in passkeys that are not removed (no approval passkey) + agent pairings in state `active`;
    `sessions` = browser sessions not ended, not expired and signed in with such a passkey, apart from `permanent`;
    removed passkeys and agent pairings that are not active only in `inactive`; `devices` the active device members of the organization by kind, never a person's access.
  - Member: `{user_id,role,own,enabled,joined_at,registered_at,restricted,counts,inactive,sessions_unlisted,passkeys:[…],agents:[…]}`, a passkey `{number,created_at,last_used_at,sessions,session_list:[{started_at,expires_at}]}`, an agent pairing `{number,kind,created_at,activated_at,last_used_at}`;
    `kind` is `local`, `remote` or `hosted`; at most 20 sessions listed per passkey, `sessions` stays complete and `sessions_unlisted` names the rest; a disabled account has `enabled` false, `counts` and `inactive` null and no items.
  - Privacy: the times of a credential or a session tell when a person was active anywhere on the platform, so they are given only for the reader's own account; for every other member they are null and `restricted` names `times`.
    `registered_at` is given for the own account and for an account registered with an invitation of this organization, else null with `registered_at` in `restricted`.
    No credential, key, session or pairing ID, no address and no token is in the answer; the items are numbered per member in the order they were set up.
- Endpoint: `POST /v1/orgs/{org}/log`
  - Right: per entry type (`04-crypto.md` §4.7)
  - Request → Response: `{expected_seq,entries[],wraps[],events[],session_vm_cpus?}` (`expected_seq` = the `seq` of the first entry in the batch = current head + 1) → `{head}`; atomic;
    a batch with a `wg_create` names `session_vm_cpus`, the size of the session VM of every workgroup it creates (`13-work-vm.md` §2; missing, outside 1 to 12 or a size name `400 vm_size_invalid`), a batch without one names none (`400 request_invalid`);
    hub runs L1–L8, W3, E1–E9, the rotation obligation (`rotation_required` if the batch does not contain exactly the rotate set R of `04-crypto.md` §4.7) and, for `device_assign`/`device_assign_org` with `platform_seq`, the platform-access rule (`platform_access_denied` unless `org.platform_access`);
    an added `device_assign_org` (or an added device in an org that uses one) only when every active device member of the org announced `log.org_assign` (`409 peer_outdated`, ADR-075 §5); every entry is the caller's: an own-identity agent's entries are `by` the agent (or its user's `accept` carrying it as the `agent` member), anything else `403 forbidden` (ADR-082)
- Endpoint: `GET /v1/wraps`
  - Right: user
  - Request → Response: `?scope=&scope_id=&epoch=` → wraps where recipient = me (an own-identity agent: recipient = the agent, ADR-082)
- Endpoint: `POST /v1/wraps`
  - Right: user
  - Request → Response: `{wraps:[{scope,scope_id,epoch,recipient_id,wrap,sig}]}` → `{stored,ignored}`; `wrapped_by` = the caller (an own-identity agent: the agent); a wrap to an agent is announced on its user's channel
- Endpoint: `GET /v1/orgs/{org}/catch-up`
  - Right: org:member
  - Request → Response: → list of `{scope,scope_id,epoch,recipient_id}` without wrap that this caller may create (W2); for an own-identity agent the slots it may fill as its user's agent, with its user's `cred` scope (ADR-082 §9.4)
- Endpoint: `GET /v1/orgs/{org}/quotas`
  - Right: org:member
  - Request → Response: → `{own:{windows:[as GET /v1/me/quotas],unreadable:{since}|null,limited:{at,until,readable}|null},operator:{granted,subscriptions:[{label,state:usable|exhausted|blocked|deferred|ignored,readable,used_percent|null,free_percent?,release_at?,resets_at,limited_at,until,fetched_at,fable?:{used_percent|null,resets_at|null,release|null}}]},platform:{available}}`:
    the caller's own subscription with its latest observed limit, the operator's subscriptions of the platform devices serving the organization when it may use them (verified platform log, ADR-079; file names only;
    optional `fable` for using Fable only, ADR-091 §3a: `used_percent`/`resets_at` of the fullest of the 5 hours, the week and the week of Fable – Fable use counts in all three, the week of Fable is a cap inside the week (2026-12-02), so the value is never freer than the general one – and `release`, the reset of the last of the 5 hours, the week and the week of Fable at 100 % or more,
    a used-up one without a known reset counting as the time of the answer; `null` while none is used up), and whether DFX access over OpenRouter is available.
    For the owner of an admin's private organization, while the switch `admin_private_accesses` is on, the operator's subscriptions are also named when an organization its owner is an active admin of may use them and a device of the private organization can serve it, those of the first such organization (ADR-1907).
    For that owner, while the rule names such organizations, the answer also holds `admin_private {state:served|withheld,bound}`: `withheld` while the private organization's candidates exceed the volume bound `bound` of ADR-1907 section 7, which then gives it only its own accesses; absent for every other caller and while the switch is off.
    No count (ADR-091 §3b): the one count of the subscriptions is the hub's `GET /v1/me/subscriptions/summary`, over every own subscription and the token files of this answer; the `summary {usable, exhausted, next_release}` of earlier releases counted only the own subscription and the token files and is gone; read log `read.org.quotas` (KOR-50, ADR-081 §6)
- Endpoint: `GET /v1/orgs/{org}/models`
  - Right: org:member
  - Request → Response:
    →
    `{default:{model_access,model_id|null},models:[{model_id,label,provider_family?,retires|null,context_window,max_output|null,price_per_mtok|null,available,state:available|quota_used_up|dfx_setting|not_preferred|no_access|not_offered,until|null,selectable,access:[{kind:subscription|operator|api_key|platform,available,reason:not_offered|no_access|quota_used_up|not_preferred|dfx_setting|null,until|null}]}],withheld:[{model_id,label,reason:verified_organizations_only|retired}]}`:
    the models one may choose for a task of the organization, one source for the web client and the agent tool (KONZEPT E-65, ADR-641 §4):
    the caller's default (`settings`), every model of the catalog in catalog order (while the feature `multi_agent` is on, each with its `provider_family`, `claude` or `openrouter`, followed by the models of the further programs' families `openai` and `google` from the hub's table `agent_hub.agents.programs.FAMILY_MODELS` with their family,
    `max_output` and `price_per_mtok` null; as its accesses a model of the second program's family `openai` names the caller's own `api_key` and `subscription` records under `CK` (the owner decision of 2026-12-14)
    and, for `subscription`, also the organization's `openai_subscription` record (ADR-1882 as amended on 2026-12-21), a model of the relayed family `google` only the caller's own `api_key` record of that family, ADR-1027 §4;
    for the owner of an admin's private organization, while the switch `admin_private_accesses` is on, that record of an organization its owner is an active admin of that a device of the private organization can serve counts as well (ADR-1907);
    with the feature off the answer is as before, without `provider_family`) and, per access (the caller's own subscription,
    the organization's pool - the DFX subscriptions it is granted and the subscriptions the one rule of the list `GET /v1/me/subscriptions` and of the placement releases for it (ADR-788: shared with it by an owner who is an active member of it or, while it is granted, with the operator's pool by an owner with the platform role `operator`;
    ADR-090 §3) -, the caller's own API key, DFX access over OpenRouter), whether it offers the model now – `not_offered` (the catalog does not allow it on that access), `no_access` (no such access), `quota_used_up` until the earliest known release of a window that counts for the model (the 5 hours, the week and the week of the model's family, for Fable the week of Fable;
    `quotas.subscription_state` with the family) or `not_preferred` (the access would offer it, but the caller's access preference does not use it:
    `auto` walks all four, `subscription` the own subscription and the pool, `api_key` and `platform` only themselves, as the hub's decision does for a task - `agent_hub.models.access.plan`, ADR-818 §2) or `dfx_setting` (a DFX access the caller's fallback settings bar, the crossing rules of ADR-081 §1 as the hub's decision applies them - `access.barred`,
    the one implementation the list and the decision share: with an own access only with `fallback_own_to_dfx`, after a used-up pool `platform` only with `fallback_operator_to_platform`) –;
    per model the hub's result for a picker (KONZEPT E-58, the clients compute none of it): `state` `available` when an access offers it now, else `quota_used_up` with `until` the earliest known release among the used-up accesses, else `dfx_setting` when only a DFX access the fallback settings bar would offer it, else `not_preferred` when only an access outside the preference would offer it,
    else `no_access` when an access the catalog allows for it is missing, else `not_offered`, and `selectable` for `available` and `quota_used_up`; `withheld` the models the provider does not offer at all.
    For the owner of an admin's private organization, while the switch `admin_private_accesses` is on, the organization's pool also holds the subscriptions and the operator's pool of the organizations its owner is an active admin of that a device of the private organization can serve, as the decision places its sessions (ADR-1907).
    Built from the catalog and the readings of `GET /v1/orgs/{org}/quotas`; read log `read.org.models`
- Endpoint: `GET /v1/platform/log`
  - Right: user
  - Request → Response: `?after=` → platform log entries
- Endpoint: `POST /v1/platform/log`
  - Right: entry signed by the platform root (operator CLI `agent-hub platform …`; no session needed)
  - Request → Response: `{expected_seq,entries[]}` → `{head}`; types of `04-crypto.md` §4.8 incl. `device_decertify` (hub then refuses the device, sets `decertified`, marks affected scopes `rotation_pending`, sends `decertified` hint; a device a platform operator retired stays `removed`: the projections of `device_certify` and `device_decertify` leave a retired device as it is, ADR-1006)
- Endpoint: `GET /v1/platform/enrollments`
  - Right: root-signed request (§1)
  - Request → Response: `?after=&limit=` (optional) → pending platform device enrollments with verified `inv_sig` (for `certify-pending`) and the platform log: without paging the whole log from its start when it has at most 10 000 entries, else `400 request_invalid` `{paging_required:true}` (an old CLI must not extend a cut log);
    with paging the entries after `after` and `next_after` (the operator CLI reads page by page)
- Endpoint: `GET /v1/platform/users/{user}` **(ADR-060)**
  - Right: root-signed request (§1)
  - Request → Response: → `{user_id,pub,account_code,created_at,platform_invite_id,registered_at,certified_seq}` of an active user (for `certify-user`), else `404 not_found`
- Endpoint: `GET /v1/platform/waiting`
  - Right: root-signed request (§1)
  - Request → Response: → `{waiting:[{org_id,wg_id,reason,tasks,oldest_at,platform_access}]}`: workgroups whose tasks wait for the operator: a device it must provide (`platform_access_required`, or `no_device` without an assignable device) or credit (`credit_exhausted`, ADR-079), oldest first (operator CLI `agent-hub platform waiting`, ADR-075 §7);
    at most 10 000 rows, the longest waiting (`truncated` when cut, ADR-086 §2)

### 4.4 Events

- Endpoint: `POST /v1/events`
  - Right: per kind (`04-crypto.md` §4.3)
  - Request → Response: `{events:[{event,notify?:bool}]}` (≤ 100) → `{results:[{id,scope_id,scope_seq,replayed}]}`; all-or-nothing; `author` = the caller (an own-identity agent: the agent; stored with `author_kind` `agent`, audited as its user);
    a `prompt`, `task.meta`, `task.fields` or `task.agent_name` names a task of the event's workgroup (`scope_id`) – for a task created in the same request the workgroup it is created in, while no stored event of another workgroup names that task ID –, else `400 header_invalid` – the same holds for these kinds on every other way into the event store (`POST /v1/tasks`, the device outbox,
    the registration of `person.request`)
- Endpoint: `GET /v1/scopes/{scope_id}/events`
  - Right: org:member (org scope) / wg:read (wg scope)
  - Request → Response: `?after=&limit=&kinds=a,b&task=&session=&ref=` (`kinds`: at most 64, ADR-1049) → `{events:[{scope_seq,received_at,event}],next_after,head}`; newest first with `before=<scope_seq>` instead of `after` (both: `400 request_invalid`;
    KOR-44): the `limit` matching events below it in descending order plus `next_before` (the smallest returned `scope_seq` while older ones exist, else null); the watched kinds `session.terminal` and `browser.action` only when listed in `kinds`; the newest page: `before` above `head`, e.g. 9999999999999999; every filter applies; both directions are read in index order (ADR-086 §2);
    a page holds at most `limit` events and at most 4 MiB of stored event bytes (header, `ct`, `sig`), always at least one event, so the answer stays below the 8 MiB a signed client accepts; `next_after`/`next_before` point behind the last event served (HOT-29)
- Endpoint: `GET /v1/scopes/{scope_id}/removed-events`
  - Right: org:member (org scope) / wg:read (wg scope)
  - Request → Response: `?task=&before=&limit=` (`task` required, else `400 request_invalid`; `limit` at most 1000) → `{removed:[{scope_seq,kind,ts,task,session,author,received_at,removed_at,reason}],next_before}`:
    the placeholders of the task's events the cleanup class `event-contents-2026-12` removed (owner decision of 2026-12-15, ADR-111 addendum 2026-12-15 on event contents), newest first below `before`; `next_before` is the smallest returned `scope_seq` while older ones exist, else null;
    a placeholder is the hub's statement of where an event stood - the header facts the hub stored beside the content, no content and no signature; `reason` is `cleanup-2026-12`; read log `read.scope.removed_events`

### 4.5 Workgroups and devices

- Endpoint: `GET /v1/workgroups/{wg}`
  - Right: wg:read
  - Request → Response: → `{wg_id,org_id,is_default,epoch,devices:[{device_id,kind,online,capacity,assigned_via:"workgroup"|"org",vms:[{vm_id,state,sessions,golden_version?,upgrade?}]}],members:[{user_id,access}],placement:{device_id,vm_id}|null,effective_placement:{device_id,vm_id}|null,default_stale:bool,vm_per_task?:bool,session_vm_cpus?:int}` (`vms`:
    the workgroup's live VMs on the device with their occupying sessions, ADR-075; `placement`, `effective_placement` and `default_stale` as in `GET /v1/workgroups/{wg}/placement`;
    `vm_per_task`: a test workgroup whose every task runs in a fresh VM of its own, ADR-112;
    `session_vm_cpus`: the size of the workgroup's session VM in packages of 1 CPU core and 2 GiB RAM, `13-work-vm.md` §2) – `members` and `my_access` (of `GET /v1/orgs/{org}`) carry the effective access, so every admin appears with `read` unless it has explicit access (ADR-058); no marker, a client derives the source from the verified log
- Endpoint: `GET /v1/workgroups/{wg}/placement` / `PUT …/placement`
  - Right: wg:read / wg:write
  - Request → Response: → / `{device_id:uuid|null,vm_id:string|null,vm_per_task?:bool,session_vm_cpus?:int}` → `{placement:{device_id,vm_id}|null,effective_placement:null,default_stale:bool,vm_per_task:bool,session_vm_cpus:int}`: a workgroup has no default device (rule E-78, ADR-075 §6 as changed):
    a `PUT` with a device is `403 placement_forbidden` for everyone, with `device_id` null it clears a default stored before (audit `wg.placement`); `placement` is such a stored default, never applied, `effective_placement` always `null` and `default_stale` true while one is stored;
    `vm_per_task` marks a test workgroup whose every task runs in a fresh VM of its own (absent in the request: unchanged; ADR-112)
  - `session_vm_cpus` is the size of the workgroup's session VM in packages of 1 CPU core and 2 GiB RAM (`13-work-vm.md` §2); every workgroup that existed before the packages has 4.
    Only an admin of the workgroup's organization changes it (`403 forbidden` otherwise); absent in the request: unchanged; null, outside 1 to 12 or a size name `400 vm_size_invalid`; the audit row `wg.placement` names the value after the change.
    The hub sends it with every session of the device state as `vm_cpus` (§6.1): a new workgroup VM gets that size, a running one keeps its size and its sessions until it is replaced.
- Endpoint: `GET /v1/workgroups/{wg}/logs` / `PUT …/logs` **(LOKI-01, ADR-775 §3)**
  - Right: wg:read / org:admin
  - Request → Response: `?before&limit` → `{released, set_by, set_at, configured, queries:[{operation_id, attempt, task_id, session_id, owner_id, triggered_by, query, start, end, limit, direction, outcome, entries, started_at, finished_at}], next_before?, truncated?}` / `{enabled:bool}` → `{released, set_by, set_at}`: the release of the workgroup for production logs (off by default;
    only an admin of its organization switches it, not on an archived workgroup, `403`; audit `logs.release` `{enabled}`; the same state again changes nothing) and the record of its log queries newest first (ADR-086 paging, key `(started_at, operation_id/attempt)`; without `before`/`limit` the newest 200 and `truncated` when cut) - the LogQL text and metadata, never a log line;
    `configured`: the hub holds a login at the log store
- Endpoint: `PUT /v1/workgroups/{wg}/host` **(ADR-904 stage S4a, decision 13)**
  - Right: wg:write (the person or the user's personal agent; the agent of a platform session `403 personal_agent_only`, stage S4b)
  - Request → Response: `{enabled}` → `{wg_id, enabled, set_at}`: the caller releases the own laptop bridge to the workgroup or takes it back (`hub.host_release`, the row stays, E-66; audit `host.release {enabled}`).
    A release needs a workgroup of the caller's private organization in which the caller is the only member with write access and no write release to support is active (`agent_hub.vault.store.owner_only`; `403 forbidden`, `detail.reason` `not_owner_only`); the hub checks the same rule again at every use.
    Taking it back is always possible
- Endpoint: `GET /v1/workgroups/{wg}/auto-merge` / `PUT …/auto-merge` **(ADR-695 §10)**
  - Right: wg:read / org:admin
  - Request → Response: → `{enabled, identity_id, set_by, set_at}` / `{enabled:bool, identity_id:uuid|null}` → the same: the auto-merge switch of the workgroup and its merge account (`hub.auto_merge_release`; without a row `enabled` true and the rest null - owner decision of 2026-12-14, ADR-695 "merge by default"; nothing merges unless `enabled` is true and `identity_id` names a merge account).
    Only an admin of its organization switches it, not on an archived workgroup (`403`); `identity_id` must be a company GitHub record of the organization enabled for the workgroup (ADR-681, ADR-113; `400 request_invalid` at `/identity_id` otherwise); the same values again change nothing; audit `workgroup.auto_merge {enabled, identity_id}`; read audit `read.workgroup.auto_merge`
- Endpoint: `GET /v1/workgroups/{wg}/merge-orders` / `POST …/merge-orders` / `POST …/merge-orders/{order}/end` **(ADR-1433)**
  - Right: wg:read / org:admin / org:admin
  - Request → Response: → `{orders:[merge_order], cut}` / `{person_id, repo, base?, until?}` → `merge_order` / → `merge_order`: the merge orders of a person (`hub.auto_merge_order`, `objects.json#/$defs/merge_order`); the hub merges every covered pull request once the mechanical conditions of auto-merge hold, without a class.
    The list holds every open order and the newest 100 ended ones, newest first, and `cut` says when older ended orders were left out (they stay, E-66).
    Only an admin of the organization sets and ends one, never a session (`403 mode_needs_instruction`) but the admin's hosted orchestrator for the admin (ADR-1528), not on an archived workgroup (`403`).
    `base` defaults to `develop` and is never `staging` or `main` (`400 request_invalid` at `/base`), `person_id` is an active member (`/person_id`), at most 50 orders are open (`400 request_invalid` at the root).
    The same open order again and ending an ended order change nothing; audit `workgroup.merge_order {person_id, until}` and `workgroup.merge_order_end {person_id, until}`; read audit `read.workgroup.merge_orders`
- Endpoint: `GET /v1/workgroups/{wg}/merge-grants` / `POST …/merge-grants` / `POST …/merge-grants/{grant}/revoke` **(ADR-1660, only while the switch `merge_requests` is on)**
  - Right: wg:read / org:member and a live merge manager / org:member and a live merge manager
  - Request → Response: → `{grants:[merge_grant], cut, can_manage}` / `{person_id, repo, base, release?, until?}` → `merge_grant` / → `merge_grant`: merge grants are deny by default, each names one person, one repository (`owner/name`) and one base (`hub.merge_grant`); a request uses it only within the organization's authorized scope.
    `release` is true exactly for a release base (`staging`, `main`; `400 request_invalid` at `/release` otherwise); `repo` of another form than `owner/name` is `400` at `/repo`, a past `until` at `/until`, a person who is no active member at `/person_id`; at most 200 grants are open.
    Only a live merge manager of the organization sets and revokes one (owner decision of 2026-12-18; anyone else, an admin too, `403 forbidden` reason `not_merge_manager`; `can_manage` says whether the caller is one).
    Never a session (`403 mode_needs_instruction`) but the manager's hosted orchestrator (ADR-1528); the same open grant again and revoking a revoked one change nothing; audit `workgroup.merge_grant` and `workgroup.merge_grant_revoke {person_id, release, until}`; read audit `read.workgroup.merge_grants`
- Endpoint: `GET /v1/workgroups/{wg}/merge-requests` / `POST …/merge-requests` / `POST …/merge-requests/{request}/cancel` **(ADR-1660, only while the switch `merge_requests` is on)**
  - Right: wg:read / wg:write / wg:write
  - Request → Response: → `{requests:[merge_request], cut}` / `{repo, number, base, head_sha, idempotency_key}` → `merge_request` / → `merge_request`: one pinned merge the hub's single executor carries out (`hub.merge_request`).
    Refusals: `403 forbidden` reason `no_grant`; `404 not_found` for a pull request the organization does not hold or no task of the workgroup is linked to; `409 conflict` reason `not_open`, `base_mismatch`, `stale_head`, `frozen`, `duplicate` or `idempotency_mismatch`; a session `403 mode_needs_instruction`.
    The same key with the same fields answers the first request unchanged; the requesting person or an admin cancels (a queued request ends at once; a running one, and a queued one that waits in its base's merge queue, is marked `cancel_requested`); audit `pr.merge_request {event, origin, state, reason, attempts}`; read audit `read.workgroup.merge_requests`.
    A refused request names every blocker in `blockers`, `[{code, text}]` in the order of the assessment, null otherwise ([ADR-1822](../adr/1822-an-authorized-agent-tells-the-hub-to-merge-now.md); the agent tool's `pr merge` asks and follows in one step)
    Since ADR-1821 a request into `main` of `dfxswiss/agent` is refused `403 forbidden` reason `release_approval_required`, whoever asks and whatever grant they hold: only two release approvals order it (next endpoint).
- Endpoint: `GET /v1/workgroups/{wg}/ci-starts?repo=&number=&before=` / `POST /v1/workgroups/{wg}/ci-starts` **(docs/platform/pull-request-records.md "The comments end"; only while the switch `ci_start_action` is on)**
  - Right: wg:read / wg:write
  - Request → Response: → `{starts:[ci_start], cut}` (a page of 20 of the pull request, newest first; `before` a start of the page before, the next page ends before it, another value `400 request_invalid`) / `{repo, number, head_sha, checks}` → `ci_start`.
    `ci_start` is `{id, repo, number, head_sha, checks, actor_id, state, reason, created_at, ended_at, device_id}`: a start of the checks `checks` of exactly `head_sha`, 0-20 names of `.agent/ci.json`, light or heavy, none for every heavy check.
    It starts them as the comment `/agent-ci run <head sha> [<check> ...]` does (ADR-889 section 2 point 5); the hub stores it `open` and answers at once (`hub.ci_start`).
    Refusals: `403 forbidden` without write rights; a session `403 mode_needs_instruction`; `404 not_found` for a pull request of a repository the organization does not keep and coordinate, or one no task of the workgroup is linked to.
    Further `409 conflict` reason `not_open`, `not_the_head`, `review1_missing` (no defect-free Review 1 of exactly that head) or `duplicate` (a start of the head is open), each audited `pr.ci_start` with result `denied`.
    `state` is `open`, `taken` or `refused` (with the controller's one `reason` `unknown_check`).
    While the row stays open, a read derives from the kept pull request `not_open` (the pull request closed), `not_the_head` (its head was pushed over) or `expired` (older than one hour).
    Audit `pr.ci_start {event, state, reason, checks}`; read audit `read.workgroup.ci_starts`; while the switch is off the routes do not exist (`404`)
- Endpoint: `GET /v1/workgroups/{wg}/release-approvals?repo=&number=` / `POST …/release-approvals` **(ADR-1821, only while the switch `merge_requests` is on)**
  - Right: wg:read / wg:write, a person in the browser only (no agent, `agents.scope.EXCEPTIONS`; a session `403 mode_needs_instruction`)
  - Request → Response: → `{requests:[release_approval_request]}` / `{target, seq, text, proposal_sig, credential_id, signature}` → `release_approval_request`: one approval of the release text `dfx-agent-release-v1` the device of deploy target `target` proposed as mailbox entry `seq` (`hub.release_request`, `hub.release_approval`).
    The caller holds a live release grant of `dfxswiss/agent` into `main` (`403 forbidden` reason `no_grant`); the text parses strictly (`400 request_invalid` at `/text`); the proposal entry exists in the workgroup (`409 conflict` reason `proposal_unknown`), names the text's SHA-256 and `not_after`, and `proposal_sig` is the device's SSHSIG over it (`proposal_mismatch`).
    The trusted configuration of the hub's host holds (`trust_unavailable`) and `target` is its one bound production target with its configured device key (`target_untrusted`); an approval key counts only when the device allowlists it (`403 forbidden` reason `key_not_allowlisted`; [release-gate-trust.md](../runbooks/release-gate-trust.md)).
    The hub's own facts hold (`expired`, `not_open`, `stale_head`, `facts_missing`, `stale_base`, `stale_tree`; a moved or expired request becomes void and answers `request_void` after), the organization is not frozen (`frozen`) and the request is not ordered yet (`request_ordered`).
    `credential_id` is an active approval passkey of the caller (`400 credential_invalid`) and `signature` its WebAuthn SSHSIG over exactly the text with the platform's RP ID and origin, UP and UV, no AT/ED and no crossOrigin (`401 signature_invalid`); one approval per key fingerprint (`key_used`), the same signature again answers unchanged.
    The device's mailbox of `target` must hold the sealed signature entry of this key over the request, stored by the approving person (`409 conflict` reason `signature_undelivered`, nothing stored; another member's entry never counts); the executor counts only approvals whose entries their own persons delivered.
    `count` is the stored approvals that still count (the key still allowlisted and its approval passkey active), never more than `approvals`; with fewer than two the request stays `open` and another allowlisted key may approve.
    A `void` request's `count` is 0, also once a withdrawn key is allowlisted again: its approvals never count again (ADR-1821 section 6), and its `pr.release_approval` row of the event `void` keeps the count at the void.
    `reason` (absent or null while nothing holds the request) is a lower-case code: a void request's reason, else its refused merge request's reason (for example `release_unapproved`), else `key_not_allowlisted` or `key_retired` for a stored approval that no longer counts.
    The approval that makes two distinct counting keys creates in the same transaction the one merge request of origin `release` (`ordered`); audit `pr.release_approval {event, pull, state, reason, count}`; read audit `read.workgroup.release_approvals`
- Endpoint: `GET /v1/orgs/{org}/merge-freeze` / `PUT /v1/orgs/{org}/merge-freeze` **(ADR-1660, only while the switch `merge_requests` is on)**
  - Right: org:member / org:member and a live merge manager
  - Request → Response: → `{frozen, set_by, set_at, can_manage}` / `{frozen}` → `merge_freeze`: the emergency stop of every merge of the organization (`hub.merge_freeze`), set only by a live merge manager (anyone else `403 forbidden` reason `not_merge_manager`), never by a session; it holds no text; audit `org.merge_freeze {frozen}`; read audit `read.org.merge_freeze`
- Endpoint: `GET /v1/orgs/{org}/merge-managers` / `POST …/merge-managers` / `POST …/merge-managers/{manager}/end` **(ADR-1660 amendment of 2026-12-18, only while the switch `merge_requests` is on)**
  - Right: org:member / org:admin / org:admin
  - Request → Response: → `{managers:[merge_manager], cut, can_manage}` / `{person_id}` → `merge_manager` / → `merge_manager`: the dedicated right to set merge grants and freeze merges (`hub.merge_manager`); every live manager (at most 100) and the newest 100 ended ones, newest first.
    Only an admin appoints and ends one, never a session (`403 mode_needs_instruction`); the person is an active member (`400 request_invalid` at `/person_id`); the same live manager again and ending an ended one change nothing.
    Ending one takes the right at once and ends no grant the manager set; audit `org.merge_manager` and `org.merge_manager_end {person_id}`; read audit `read.org.merge_managers`
- Endpoint: `GET /v1/workgroups/{wg}/merge-constraints` / `PUT …/merge-constraints` **(ADR-1316 D-7, ADR-1660 amendment of 2026-12-19)**
  - Right: wg:read / wg:write (never a session, `403 mode_needs_instruction`)
  - Request → Response: → `{constraints: merge_constraints|null, newest_seq}` / `merge_constraints_publication` `{scope_seq, event_id, merge_criteria, separate_duties, protected_branches}` → `merge_constraints`: the merge constraints of the workgroup's settings in the clear (`hub.wg_merge_constraints`), which the hub applies to its own merges while `current` and not `disputed`.
    The hub keeps a publication only for exactly the newest `settings.workgroup` event of the workgroup scope it holds (`scope_seq` 0 and `event_id` null: none), else `409 conflict` reason `settings_stale`.
    Only the event's author (a person) sets its row; another person only confirms a kept row (`409 conflict` reason `not_settings_author` without one).
    No device publishes them (KONZEPT E-88, ADR-1316): a workgroup no person published has no kept constraints, and its finished links wait `constraints_unjudged` (WP-29a: no device merges instead).
    The same event with other constraints disputes the row and is `409 conflict` reason `constraints_mismatch` (also every later publication of that event); the same ones are unchanged.
    The web client and `agent-platform wg settings` publish right after every save; audit `workgroup.merge_constraints {scope_seq, passed_verdicts, verdict_profile, checks_green, github_approvals, separate_duties, protected_count}`, a dispute as result `rejected` with `disputed` true; read audit `read.workgroup.merge_constraints`
- Endpoint: `GET /v1/workgroups/{wg}/mac-booking` / `POST …/mac-booking` / `PUT …/mac-booking/holder` / `POST …/mac-booking/end` **(ADR-1106, only while the switch `mac_booking` is on)**
  - Right: wg:read / wg:write / wg:write / wg:write
  - Request → Response: → `{booking, can_end, agents, hours, mac_hour_micro_usd, minimum_charge_micro_usd}` / `{session_id, hours}` → the same / `{booking_id, session_id}` → the same / `{booking_id}` → `{booking}`.
    `can_end` is true while the booking is active and its minimum period passed (the client computes nothing).
    `booking` is the workgroup's live booking of a dedicated Mac (`hub.mac_booking`: `state`, `device_id`, `booked_by`, `minimum_hours`, `created_at`, `started_at`, `minimum_until`, `ends_at`, `ended_at`, `ended_by`, `minimum_charged`, and `holders` with `assigned_by`: the newest 100, oldest first, and `holders_truncated` true when older ones exist), `null` without one.
    `agents` are the live sessions of the workgroup with `takes_mac` (newest first, at most 200), `hours` the hours a member books (24 to 168), and the prices those of the list in force (null without one); read audit `read.workgroup.mac_booking`.
    A member books the Mac for a live session of the workgroup (`400 request_invalid` at `/session_id` otherwise; `409 conflict` with `exists` while a booking lives, `no_mac` when the session's device carries no booking); audit `mac_booking.book {booking_id, session_id, hours}`.
    A member gives the live booking's Mac to another session of the workgroup (`404` for another booking ID; `409 conflict` with `other_device` for a session on another device, `booking_pending` while the booking waits for the `mac.request` that created it); audit `mac_booking.assign {booking_id, session_id}`, also when the session already holds it.
    The end is a member's, only for the live booking of the workgroup (`404` for any other ID), never on an archived workgroup (`403`), and only once the minimum period passed (`409 conflict`, `detail.reason` `minimum_not_passed`); audit `mac_booking.end {booking_id, minimum_until}`
- Endpoint: `POST /v1/workgroups/{wg}/vms/{vm}/switch`
  - Right: wg:read + org:admin
  - Request → Response: `{}` → `{vm_id,device_id,golden_version,requested,requested_at|null,upgrade|null}`: a member with administration rights asks the device to switch the workgroup VM to the newest golden now (`404 not_found`: no live VM of the workgroup; `403 forbidden` without `org:admin`);
    stored and the device woken (hint `reconcile`) only while the device reports the VM outdated (`upgrade`), audited either way (`vm.switch_requested {vm_id,device_id,requested}`); `requested_at` is the time of the newest request (HOT-24: a repeated request confirms the holds shown then); the answer is the preview: holds and the paused sessions that move along.
    The device applies its own rules (ADR-093 §§1, 5): a request moves a session held `checkpoint_impossible` (it continues without the state of the old VM, from `checkpoint_at` or fresh) only when the device had reported that hold before `requested_at` (ADR-093 addendum HOT-24).
    `vms[].upgrade` of `GET /v1/workgroups/{wg}` is the same status.
    Both serve the status as the device reported it with what the hub derives from it (KONZEPT E-58, clients compute neither): `status` `switching`, `moves` (waiting without holds:
    it moves at the next pass) or `held`, and `without_state:[{session_id,checkpoint_at|null}]`, the sessions a switch by hand continues without the state of the old VM (the `checkpoint_impossible` holds that name a session)
- Endpoint: `GET /v1/workgroups/{wg}/device-candidates`
  - Right: wg:write
  - Request → Response: `?before=&limit=` (optional) → platform devices `{device_id,platform_seq,pub,online,capacity}` ordered by free capacity (§4.6.2); without paging at most 10 000 (the newest enrolments, `truncated`); a page keeps the order `enrolled_at DESC, id DESC`
- Endpoint: `GET /v1/workgroups/{wg}/pr-links/{epoch}/{tag}`
  - Right: wg:read
  - Request → Response: → `{task_id,session_id,linked_by,sealed,created_at,outcome,outcome_at,watch,untold,auto_merge,obligation}` of the pull request whose opaque tag (`04-crypto.md` §4.11) is linked under an epoch of the workgroup:
    exactly one of `session_id` (registered by the device) and `linked_by` (linked by a person), `sealed` the body of §4.11a (null from an older runner), `outcome`/`outcome_at` as in `pr_link_row` below, `watch` the merge state the platform keeps `{state,checked_at,conflict_since,told_at,current}` (ADR-608; null before the first report;
    `current` is the hub's decision, on its own clock, whether the state may be shown as it is - `merged` always, `clean`, `conflict` and `closed` while the report that read them, or the hub's own write of a closed task's link from its reader (ADR-608 amendment of 2026-12-22), is at most 15 minutes old (counted from `checked_at`), `checking` never -,
    so no client computes that rule, KONZEPT E-58), `untold` `{since,basis,reason}` or null (ADR-608 amendment of 2026-12-12, `api/objects.json#/$defs/pr_untold`;
    `basis` `conflict`, `read` or `linked` says what `since` is - the time the conflict became untold - its first report, or the first key after one a session of the task was told of;
    a newer key of a conflict nobody was told of (the base moved) keeps it, the last report that read the link, or the link's creation without any report:
    the link of an open task - its own or one that works on the link of a closed task - whose current conflict no session of that task was told of, or that no report read, for longer than the bound of 15 minutes (`watch.BOUND_S`), with the time it counts from (the time the conflict became untold - its first report, or the first key after one a session of the task was told of,
    the last report that read the link, or the link's creation without any report) and the hub's reason - `unsealed`, `no_session`, `unplaced`, `device_away`, `session_ended`, `reader` (with `read`),
    `untied` (a named pull request of a covered repository its records do not tie to the watching task) from its own rows first, then the device's reported reason, else `unreported`, `untold` or `unread`), `auto_merge` the link's auto-merge as the hub decides it (ADR-695 §10 point 7,
    `api/objects.json#/$defs/pr_link_auto_merge`): `{setting,conditions,effective,state,reason,refusals,updated_at}` and, only while `reason` is `not_eligible` (ADR-1276), `class_reason` (`no_class`, `unread` or `not_asked`) - the setting (`on`, `off`, `inherit`:
    a candidate by default since the owner decision of 2026-12-14, ADR-695 "merge by default"; `off` is the opt-out, and the setting shown is the effective one: `off` while any link of the same core pull request that is not `merged` is `off`, ADR-695 §1, amendment of 2026-12-22) with its extra conditions `{github_approvals,checks,quiet_minutes}`,
    `effective` whether the link is a candidate (the setting is not `off`, the workgroup switch is on with a merge account, the task is open, the pull request has no outcome and the hub has not ended it), `state` (null for a link nothing wants,
    for a link of a closed task and for a link whose pull request ended without the hub's merge - only the hub's own `merged` stays shown, and `merging` while the outcome of the hub's ordered merge is pending, until the device's outcome of it is taken -;
    a link that is not set `off`, while its task is open and its pull request has not ended, shows `waiting` already before the hub's first decision, with `not_read_yet` or the switch's reason; else `waiting`, `merging`, `merged`, `stopped`) with its `reason` (`enums/auto-merge-reasons.json`;
    a link not set `off` that the switch or a missing merge account holds shows `waiting` with `workgroup_off` or `no_merge_account`, `merging` instead while the outcome of an ordered merge is pending), the refusals of the current head and the time of the last change; `404 not_found` for an unknown or malformed epoch or tag (ADR-072 §8, ADR-084 §1);
    `obligation` what the merge of the link left open as in the list below (ADR-1153 decision 8, `api/objects.json#/$defs/pr_link_obligation`; null without one), so `pr show` and the involvement read (`link` of `GET …/pr-involvement/{epoch}/{tag}` and `GET /v1/me/pr-involvement`) carry it too
- Endpoint: `GET /v1/workgroups/{wg}/pr-links?task=&cursor=&limit=&state=` **(KOR-48)**
  - Right: wg:read
  - Request → Response: → `{items:[pr_link_row],next_cursor}`: the links of the workgroup, or of one of its tasks, newest first (`created_at`, then epoch and tag descending), `limit` 1–200 (default 100), opaque `cursor` (malformed: `400 request_invalid` at `/cursor`);
    `state=open` (contracts/changes/PR-LIST-OPEN.md) lists only the links the hub keeps as open - no `outcome` and no kept `watch` state `merged` or `closed` - from the partial index `pr_link_open`, so a client lists the open pull requests in one page instead of reading every link the workgroup ever had (any other value: `400 request_invalid` at `/state`);
    without `task` that list holds only the counted link of each pull request (PR-LINK-SAME below);
    `state=obligation` (ADR-1153) is a second allowed value: it lists only the links whose merge obligation is open ("merged, review pending", "merged, fix pending");
    `titles` per task of the page its newest `task.meta` event exactly as stored or null (PR-LIST-OPEN: a client names the listed tasks without reading every title event of the workgroup; absent from an older hub);
    `pr_link_row` = `{epoch,tag,sealed,task_id,session_id,linked_by,created_at,outcome,outcome_at,watch,untold,auto_merge,watching_task_id?}` (`watch`, `untold` and `auto_merge` as in the row above, ADR-608, ADR-695; `untold` `{since,basis,reason}`, `basis` `conflict`, `read` or `linked` saying what `since` is;
    every row of this list also carries `obligation` (ADR-1153; optional in `pr_link_row`) `{state, opened_at, fix}` or null: what the merge of the link left open, `state` `review`, `fix` or `met`, `fix` the link `{epoch, tag}` or the core pull request `{number}` that fixed it;
    a task's list (`?task=`) also holds the links of closed tasks that the task is the watching task of (ADR-608, adopted links), each with `watching_task_id` = that task; optional: the `link` of the `POST` answer below has none of them; the `link` of `pr-involvement` carries all three); nothing about a pull request is in clear (ADR-084 §1);
    `outcome` (`merged`, `closed`) and `outcome_at` (GitHub's time) are what the device that registered the link reported (`POST /v1/device/pr-outcomes`), both null while it is open or nothing was reported and for a person's link: a client shows such a link as it is and asks no device for its state (contracts/changes/PR-LINKS.md, [KONZEPT E-58](../KONZEPT.md#e-58));
    a link the hub booked from the conflict watch before its device reported it (ADR-608, HOT-53) carries the hub's time of the watch's read as `outcome_at` until the device's report brings GitHub's time;
    every other form of a link (one tag, the device's read, `POST`, the `link` of `pr-involvement`) carries the same two fields;
    no link row carries anything of auto-fix (ADR-1088 §13): a client reads it by the repository and number of the link's opened body (`GET /v1/orgs/{org}/pulls/auto-fix` below);
    every row of this list also carries `assignee_id` (the responsible person a member set for the link by hand, or null: the responsible person of its task) and `stale`;
    `stale` says whether the link is still open, as the open list, and older than 24 hours by the hub's clock (`created_at`; the hub decides the age, KONZEPT E-58);
    both are optional in `pr_link_row` because the other forms do not carry them (contracts/changes/PR-AGE-RESPONSIBLE.md);
    the first page of a workgroup's open list (`state=open`, no `task`, no `cursor`) adds `counts` `{open,conflict,untold,waiting,stale}` over every open pull request of the workgroup, not only the page's - kept watch state `conflict`, `untold` past the bound of ADR-608, auto-merge state `waiting` (ADR-695) and `stale` -, read with the same functions as the rows;
    each figure takes only the counted link of a pull request, one per pull request linked under several key epochs (PR-LINK-SAME below);
    while the feature `pulls_stale_by_person` is on (§4.1, contracts/changes/PR-STALE-BY-PERSON.md) every row of this list also carries `person_id`, the link's responsible person by the hub's one rule (`agent_hub.contexts.store.responsible_sql`: `assignee_id`, else the task's `assignee_id`, else its `owner_id`, an agent read as its user, `agent_hub.tasks.people.PERSON_SQL`);
    and that first page adds `stale_people` `[{person_id,count}]`, per responsible person the number of open pull requests (counted links) older than 24 hours, the most first and then by `person_id`, counted from the same rows and the same line as `counts.stale`, so the numbers add up to it and every link has a person;
    that first page reads every counted open link in one statement, so its rows, `counts` and `stale_people` are of one moment and `counts.stale` and `stale_people` always agree;
    a row's `stale` flag is derived with the separately read kept watch state, so a watch state written between the two reads can make a single row differ for that answer, and a later page is read at its own, later moment;
    while the feature `pulls_one_page` is on (contracts/changes/PULLS-ONE-PAGE.md) the query `person` (a user ID, malformed: `400 request_invalid` at `/person`) of `state=open` and `state=obligation` keeps only the links whose responsible person by that rule is that user, in the rows, `next_cursor`, every figure of `counts` and `stale_people` alike;
    with `task` or without one of those two states `person` is `400 request_invalid`, like an unknown query;
    while it is on, the first page with `stale_people` also adds `open_people` `[{person_id,count}]`, per responsible person the number of open pull requests (counted links), counted from the same rows as `counts`;
    while it is off `person` is no parameter of the route and is refused like any unknown query
- Endpoint: `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/assignee` **(PR-AGE-RESPONSIBLE)**
  - Right: task:write
  - Request → Response: `{assignee_id:uuid|null}` → `{assignee_id}`: a member sets the responsible person of one link by hand (`hub.pr_link.assignee_id`), or null for the responsible person of its task.
    While the feature `pulls_stale_by_person` is on the answer adds `person_id`, the link's responsible person now by the hub's rule (PR-STALE-BY-PERSON).
    The person is an active user member of the organization, as for a task (`400 request_invalid` at `/assignee_id` otherwise); the same value changes nothing.
    Audit `pr.assignee {epoch, assignee_id}` with the tag as target; an unknown or malformed link `404`
- Endpoint: `POST /v1/workgroups/{wg}/pr-links` **(KOR-48)**
  - Right: wg:write
  - Request → Response: `{epoch,tag,sealed,task_id}` → `201 {created:true,link}` or, for a tag linked already under that epoch (by anybody, for any task), `200 {created:false,link}`: a person links a pull request to a task by its address; the task must be in the workgroup (`400` at `/task_id`), the epoch the workgroup's current one (`400 epoch_stale`); audit `pr.linked {epoch, replaced:false}`
    While the feature `pulls_stale_by_person` is on the `link` of the answer adds `person_id`, the link's responsible person by the hub's rule (PR-STALE-BY-PERSON).
- Endpoint: `POST /v1/workgroups/{wg}/pr-links/same` **(PR-LINK-SAME)**
  - Right: wg:write
  - Request → Response: `{places:[{epoch,tag}]}` (2 to 200, at most one per epoch, else `400 request_invalid` at `/places`) → `{changed}`: a member names the tags of one pull request under the workgroup's epochs, which a client that holds the keys computed (`agent-platform pr same`).
    The hub marks the links of the workgroup among them, and those marked with one of them before, with the oldest of them by `created_at`, epoch and tag (`hub.pr_link.same_epoch`, `same_tag`); `changed` is the number of links it marked, 0 when fewer than two tags have a link.
    Audit `pr.same {epoch, same_epoch, same_tag}` per marked link with its tag as target.
    Only a merged link ends a pull request.
    A pull request is open while none of its links is merged and at least one of them has not ended (no outcome, no kept watch state `merged` or `closed`); it is one row and counts once.
    Its age is that of its oldest link that has not ended; its facts (watch, untold, auto-merge, obligation) and its person are those of its link the conflict watch watches now, else of its newest link that has not ended.
    The open list of the workgroup (`state=open` without `task`) shows that link with that age as its `created_at`, and its `counts`, `stale_people` and `open_people` count the same rows; nothing is deleted, and a task's list, the list of every link and the single read show each link as before
- Endpoint: `DELETE /v1/workgroups/{wg}/pr-links/{epoch}/{tag}` **(KOR-48)**
  - Right: wg:write
  - Request → Response: → `{deleted:true}`: removes a link a person made (audit `pr.unlinked {epoch}`; the row with `linked_by` stays in `row_history`, E-66); a link the device registered stays (`409 id_conflict`); unknown `404`
- Endpoint: `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge` **(ADR-695 §10)**
  - Right: wg:write
  - Request → Response: `{setting, conditions?}` (`setting` `on`, `off` or `inherit`; `conditions` `{github_approvals 0-10, checks (0-20 distinct names of printable ASCII, 1-200 characters, no space at either end), quiet_minutes 0-1440}`, each field optional and absent meaning none;
    `conditions` absent keeps the stored ones - the agent tool sends none without a condition option -, `{}` clears them) → the link's `auto_merge` (as in `GET …/pr-links/{epoch}/{tag}`): a person sets auto-merge of one link (`hub.pr_link_auto_merge`; the setting replaces the previous one).
    `off` is the opt-out of the merge by default of the owner decision of 2026-12-14; `on` and `inherit` both leave the link a candidate while no other link of its pull request is `off`.
    An `off` holds for the pull request (ADR-695 §1, amendment of 2026-12-22): while any link of the same core pull request that is not `merged` is `off` - of any session, task or workgroup; a link's `closed` may be stale after a reopening -, every link of it is no candidate, and the `setting` of its `auto_merge` is that effective `off`.
    A person's `on` or `inherit` also takes back the `off` of every other link of the same pull request in the workgroup, each audited as that link's own `pr.auto_merge_setting`; an `off` of a link of another workgroup stays, and a session sends only `off`.
    A link the hub stopped (three refusals) or that holds a refusal of its current head starts afresh (`waiting`, no attempt, no refusals).
    A link that waits for the outcome of an ordered merge (`merging`) keeps that attempt for the report only (`hub.auto_merge_state.restarted`; the device may have merged it already): it is never ordered again, its reported `merged` is taken (audit and metric), and a refusal or an outdated attempt then starts the link afresh as the setting asks.
    The same setting and conditions of a link that holds none of these, or whose attempt was restarted already, change nothing; audit `pr.auto_merge_setting {epoch, setting, github_approvals, checks (their number, never a name), quiet_minutes}` on the link's task; an unknown or malformed link `404`
- Endpoint: `GET /v1/orgs/{org}/pulls/auto-fix?pull=<owner>/<name>#<number>` **(ADR-1088 §10, §13; feature `auto_fix_conflicts`)**
  - Right: org:member
  - Request → Response: `pull` 1 to 50 times (`#` sent as `%23`) → `{items: [{pull, auto_fix}]}` in the order asked: `pull` in lower case and its `auto_fix`, null for a pull request the hub's central state does not hold in the organization.
    `auto_fix` is `{setting, effective, state, reason, last_ordered_at, order, step}`: the setting, whether it is in effect, `idle` or the state of the newest order - `ordered`, `handed`, `taken`, `blocked` - with the reason of a blocked one,
    when the hub last ordered a fix, the newest order `{id, state, at}` and the step that unblocks a blocked one `{reason, url}` (`url` the install link of the platform's App on a fork's owner for `fork_unwritable` where the owner is known, else null).
    A missing, malformed or over-long `pull` list is `400 request_invalid` at `/pull`; audit `read.org.pulls_auto_fix`; while the switch is off the route does not exist (`404`).
- Endpoint: `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix` **(ADR-1088 §7; feature `auto_fix_conflicts`)**
  - Right: wg:write on the workgroup of the pull request's newest task link; org:admin for a pull request no task is linked to yet
  - Request → Response: `{setting}` (`on` or `off`) → the pull request's `auto_fix` (as the read above): a person switches auto-fix of one pull request of the hub's central state on or off (`hub.pr_fix_setting`, updated in place; a pull request without a row is `on`).
    A session's request (an agent whose pairing belongs to a session) is `403 forbidden`; the user's hosted orchestrator switches it for its user (ADR-1528).
    `off` outdates an open order that was not handed yet (never sent, it is cleared and uses up nothing); a handed one runs to its end.
    `on` again makes the hub's next decision order a conflict that is still open, also on the same head and base, unless an order of that head and base was handed before (ADR-1088 §4).
    The same setting changes nothing; audit `pr.auto_fix_setting {pull_id, setting}`; a person without the right `403 forbidden`; a pull request the central state does not hold in the organization `404`; while the switch is off the route does not exist (`404`).
    While another request holds the pull request longer than 50 ms (`agent_hub.autofix.store.LOCK_WAIT_MS`, ADR-1088 §14) it answers `503 unavailable` with `Retry-After: 1` and changes nothing.
- Endpoint: `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}` **(ADR-650)**
  - Right: wg:read
  - Request → Response: → `{link,involved,truncated,tasks,tasks_truncated}`: who took part in the pull request of the opaque tag - `link` as `GET .../pr-links/{epoch}/{tag}` answers it or null; `involved` every `pr_involvement_row` `{id,task_id,session_id,user_id,role,sealed,at}` oldest first (at most 1000;
    exactly one of `session_id` - the acting session of a succeeded operation, `id` the operation - and `user_id` - a person who asked, role `asked`; `sealed` the body of `04-crypto.md` §4.11a bound to the row's task and origin);
    `tasks` every task named, the link's task first (at most 100), `{task_id,state,created_at,sessions,sessions_truncated}` with its sessions oldest first (at most 200: `{session_id,parent_session_id,depth,state,model_id,created_at,ended_at}`, main sessions and the subagents under them);
    neither link nor row: the empty form (`link` null, no rows, no tasks), so a `404` means a hub without this route; the clients show `truncated`, `tasks_truncated` and `sessions_truncated` as an incomplete list; read audit `read.workgroup.pr_involvement`
- Endpoint: `POST /v1/workgroups/{wg}/pr-involvement` **(ADR-650)**
  - Right: wg:write
  - Request → Response: `{id,epoch,tag,sealed,task_id,role:"asked"}` → `201 {created:true,involvement}` or, for the same request again (also sealed anew), `200 {created:false,involvement}` with the stored row: a person asked a task of the workgroup to work on the pull request (`pr fix-conflicts`, "Fix conflicts");
    the task in the workgroup (`400` at `/task_id`), the workgroup's current epoch (`400 epoch_stale`); another person, task, tag or role under the ID `409 id_conflict`; the ID of an operation is the device's row's (`400` at `/id`); audit `pr.involved {epoch, role}`
- Endpoint: `GET /v1/me/pr-involvement?at=<wg>.<epoch>.<tag>` **(ADR-930)**
  - Right: user
  - Request → Response: → `{places,tasks,unread}`: who made and who took part in one pull request, in every named workgroup the caller reads, in one read (`pr who`, `pr show`); `at` repeated, 1 to 200, the opaque tag of the pull request under one workgroup epoch the client holds (`400 request_invalid` at `/at` when absent, more or malformed);
    `unread` the named workgroups the caller does not read (`wg:read` as on the workgroup route), sorted - their tags are not looked at; `places` every named tag of a readable workgroup a link or a row names, `{wg_id,org_id,epoch,tag,answer}` with `answer` exactly as `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}` answers it (a tag nothing names is left out);
    `tasks` every task the answers name, `{task_id,org_id,wg_id,number,state,owner_id,owner_kind,person_id,title}` - `person_id` the owner itself (`owner_kind` `user`) or the user of the owning agent (`agent`), `title` the task's newest `task.meta` event exactly as stored or null (the client opens it),
    `assignee_id` the task's responsible user or null and `opened` its oldest `task.meta` events exactly as stored (at most 3, oldest first; contracts/changes/PR-LIST-OPEN.md: the responsible person of a pull request is the assignee, else the first signed author of these that is a person or an agent account, resolved by the client through the verified log; both absent from an older hub);
    the hub finds the tags through the keys of `pr_link` and `pr_involvement` (no scan over tasks, no GitHub call); read audit `read.me.pr_involvement`
- Endpoint: `GET /v1/orgs/{org}/devices`
  - Right: org:member
  - Request → Response: `?before=&limit=` (optional) → devices of the org and platform devices assigned to its workgroups: `{device_id,kind,state,online,last_seen_at,agent_version,capacity,assigned_wgs,assigned_org,vms:[{vm_id,wg_id,state,sessions}],retired}` (`assigned_org`: assigned to the whole organization, ADR-075 §5; `vms` only of workgroups the caller may read;
    `retired`: null, or `{at,by,reason}` for a device a platform operator retired, ADR-1006 - its row stays with `state: "removed"` and no VMs while it is still an active member of the org, and the clients leave it out of their device lists and show its owed removal to the org's admins); without paging at most 10 000 (`truncated`)

- Endpoint: `PUT /v1/orgs/{org}/devices/{device}/operator-root` **(ADR-820, WP-00)**
  - Right: org:admin
  - Request → Response: `{guest_operator_root}` (true, false, or null to withdraw the override) →
    `{field,scope,kind,device_id,value,changed}`: an admin of the organisation that owns the device sets whether the
    runner account gets root in the guest VMs of that one device (ADR-465 section 6; the device state's
    `decisions.guest_operator_root`, `hub.device_decision`); null lets the default of organisation devices (off) apply.
    The same value again writes nothing (`changed: false`); a change writes the audit row `device.decision` and sends
    the device a `reconcile` hint.
    `403 forbidden` for anyone but an admin of the organisation, `404 not_found` for a
    device that is no active device of the organisation (a platform device too), `409 decision_ignored` (pointer
    `/device`) while the device's runner is below version 19, which ignores
    `decisions` and keeps its own former setting, `400 request_invalid` for another value.
    The hub's minimum runner version stays 6 (ADR-1932); a later release raises it to 19 once every device runs 19.

### 4.6 Tasks and sessions

- Endpoint: `POST /v1/tasks`
  - Right: wg:write
  - Request → Response: `{task_id,wg_id,events:[task.meta,prompt],placement?:{device_id,vm_id?}|"automatic",github_identity?,model_id?}` → `{task,session:{session_id,state,device_id,estimate_ms},events:[…]}`;
    `model_id` (KONZEPT E-65, ADR-641 §1): the task's model, stored as `task.model_id` (also for a captured task, for its first start), a model the catalog allows for some access kind (`400 params_invalid` at `/model_id`; null is no model ID: `400 request_invalid`;
    a device without the feature `task.model` refuses nothing: the task's sessions go only to a device that announced it, else it waits `device_outdated`, §4.6.2, ADR-641 §2 as amended 2026-12-12), and a repetition names the same (`409 id_conflict`);
    without it the owner's default applies - else, while the feature `task_handling` is on, the organization's role model of the task's handling (§4.15a, ADR-1012 §4), and a repetition without `model_id` matches that stored role model; the task is always created – without a device it waits `scheduling` with a reason of §4.6.2 (ADR-075 §7; `409 no_device` is no longer answered).
    `placement` (else automatic; `"automatic"` the same, one request – a repetition compares it with no stored choice): a device only from a platform operator (rule E-78 point 6), a preference the scheduler leaves when that device cannot take the task (§4.6.2), audited as `task.placement`;
    `403 placement_forbidden` for a caller without the platform role `operator` or a device that is not a candidate of the workgroup, `409 placement_invalid` for a device a platform operator closed for new sessions (pointer `/placement/device_id`, ADR-075 addendum 11) or a VM that is not a live VM of the workgroup on that device (pointer `/placement/vm_id`);
    `github_identity` (KOR-47, ADR-078 §3, ADR-113): an own record of the caller, or a company record of the task's own organization that is enabled for the task's workgroup (`github_enablement`) while the caller is an active member of that organization and the organization is not private, else `403 identity_forbidden`;
    `409 peer_outdated` while an active device of the organization has not announced `github.identities`; `analysis {scope:"org"|"wg",since?,until?}` (KOR-53, ADR-097 §1): a task of the kind analysis – `until` default now (at most one minute ahead), `since` default 7 days before, at most 92 days (`400 request_invalid` with the pointer), stored as `task.analysis`;
    the task gets the snapshot of the built-in profile `analysis` (reach `all` for scope `org`, `workgroup` for `wg`) in the creating transaction; `409 peer_outdated` while a device of the organization has not announced `agent.profiles` and `platform.analysis`; a repetition must name the same scope and explicit times (`409 id_conflict`); audit `task.create` with `analysis`
- Endpoint: `GET /v1/workgroups/{wg}/tasks`
  - Right: wg:read
  - Request → Response: `?state=&before=&order=` → tasks newest first (`order=created`, default) or by latest activity (`order=activity`, KOR-32) `{task_id,owner_id,state,created_at,last_activity_at,main_session_id,title_event_id,number,name_event_id}` (`number`: the task's number in its organization, the handle `#<number>` of its main agent;
    `name_event_id`: the newest `task.agent_name` event or null; ADR-095 §1–2); every row carries `attention` (the task's `attention_row`, §4.6.0, null before the backfill derived one; contracts/changes/ATTENTION-STATE.md), so a list shows the hub's state of every row (the web client its situation word and status mark, 06-web.md §5.1a);
    every task row - here, in `GET /v1/tasks/{task}`, the attention and main-agent lists, the `task` frame and the device's task reads (§6.1) - carries `pr_links` (the number of pull requests linked to the task) and `pr_open` (those without an outcome), and every change of a task's links sends its `task` frame:
    a client shows a task's links from them and the task's own list (`pr-links?task=`), never by filtering the links of the workgroup (contracts/changes/PR-LINKS.md).
    While the feature `work_management` is on (§4.1), the answer carries `readers`: per task of the page, in the order of `tasks`, the `task_reader` `{task_id, …}` – what the answer holds for the caller alone (ADR-906, contracts/changes/WM-01.md).
    A task row is the same for every reader and is sent as a frame, so nothing that depends on the caller stands in it; the reader object is answered only beside the rows of the caller's own answer and never in a frame.
    Its fields, each added by the package of its data: `watching` (boolean: whether the caller watches the task; ADR-906 §9, WM-16a, contracts/changes/WM-16a.md).
    Its fields are an extension point of the hub (`agent_hub/<area>/task_reader.py:FIELDS`); until a package registers one it holds `task_id` alone.
    Absent while the feature is off
- Endpoint: `GET /v1/tasks/{task}`
  - Right: task:read
  - Request → Response: → task + sessions (tree) + usage per session + latest transitions + `attention` (the task's `attention_row`, §4.6.0, or null before the backfill derived one; the state of its agent on the web client's tab "Details", 06-web.md §5.2b) + `model_switch` (the task's newest model switch, null without one;
    §4.6 "Facts of tasks and sessions") + `usage`: the task totals of the chat's usage strip (`task_usage` `{input_tokens, output_tokens, cache_tokens, value_micro_usd, value_bases, context_share|null, updated_at|null}` over every session of the task, computed by the hub - the same function fills the summary of §4.11;
    `updated_at` is the task's newest counter, null before the first one) + `reader`, the caller's `task_reader` of the task, only while the feature `work_management` is on (see `GET /v1/workgroups/{wg}/tasks`)
- Endpoint: `POST /v1/tasks/{task}/prompts`
  - Right: task:write
  - Request → Response: `{event, running_only?}` (kind `prompt`) → `{scope_seq,session_id}` (resumes or restarts the main session, §4.6.3;
    with `running_only: true` never starts a main session or reopens the task: no main session, one `stopping`/`stopped`/`failed` or a closed task is `409 orchestrator_unavailable` `not_running`, nothing stored, decided under the task's locks - the agent tool sends it with every prompt of a `channel`, a Telegram text, ADR-706)
- Endpoint: `PUT /v1/tasks/{task}/model`
  - Right: task:write
  - Request → Response: `{model_id|null}` → `{}`: the task's owner chooses the task's model or clears it (null: the owner's default `settings.model_id`; any other writer `403 forbidden`: the task runs on its owner's accesses); a model the catalog allows for some access kind (the union of `/v1/config.models`), else `400 params_invalid` at `/model_id`;
    choosing one is never refused for a device that has not announced the device feature `task.model` - the task's sessions are placed only on a device that announced it, else the task waits `device_outdated` (§4.6.2, ADR-641 §2 as amended 2026-12-12),
    and a main session of the task placed on a device without it whose start the hub has not seen begin (`requested`) is ended `failed` with the hub's reason `model_outdated` (no start failure of the device, no automatic attempt;
    hint `reconcile` to that device) and continued by a successor with a new session ID placed for the model - also for a start without a prompt (`start: true`) unless a person interrupted it without a waiting instruction;
    a start a person stopped is already `stopping` and is not ended for the model -, whose first transition `requested` and audit `session.requested` carry the reason `model_outdated` (no device failure;
    it takes over the undelivered prompts, §4.6.3), which acts for the author of the first prompt it takes, else for the person the ended start was for (`triggered_by`), and whose `session_row` names `failover_of` with `model_outdated: true` - unless the ended start itself continued an earlier session (`failover_of` set, e.g. the successor of a session lost with its device):
    then the successor takes over its `failover_of` and pinned checkpoint, continues that session (listed in `failovers` with `from_session` = it, §6.1) and its row says `model_outdated: false` (a start the device already began may still run there briefly until it reconciles; its later reports are refused);
    a subagent accepted before the choice that still waits to start (`requested`) on such a device is ended the same way (`failed`) and not continued - on the parent's own device that device stops it at its next reconcile, at the earliest 60 s after the child was created (`FRESH_S`;
    a start it already began may run on the access default until then), and the parent reads it `stopped` (its device answers `get_subagent_result` from its own store); on another device (ADR-631 §7) the parent's remote record takes the `failed`, so its waiting `subagent.request` fails with `upstream_error` and a read answers `failed`;
    either way the parent may ask again; audit `task.model {model_id}` (none for an unchanged value), the `task` frame and the hint `reconcile {}` to the devices of the task's live sessions:
    the task's next main session runs on the new model (a running session keeps the model it is bound to, ADR-791, superseding ADR-641 §3), every subagent that names no model of its own on its next start
    (unless the task's owner set a model for their subagents, `settings.subagent_model_id`, which comes before the task's model, ADR-1032) (KONZEPT E-65, ADR-641 §1–3)
- Endpoint: `PUT /v1/tasks/{task}/github-identity`
  - Right: wg:write
  - Request → Response: `{identity_id|null}` → `{}`: set or clear the task's GitHub identity (same checks as at creation, and the task owner must also be able to use it: the task acts with the owner's records, whoever of its writers chooses, ADR-628, ADR-636 - `403 identity_forbidden` for another writer's own record; clearing is always allowed; audit `task.github_identity`; KOR-47)
- Endpoint: `GET /v1/tasks/{task}/queue`
  - Right: task:read
  - Request → Response: → `{task_id,prompts:[{event_id,author_id,via_agent,scope_seq,received_at,session_id,device_id,state:"waiting"|"waiting_for_device"|"withdrawing",undelivered?:{since,reason}}],withdrawals:[{event_id,state:"withdrawn"|"withdrawing"|"too_late",requested_at}]}`:
    the prompts not yet delivered to a live main session in event order, and the task's withdrawals (newest first, ≤ 100) - §4.6.4; at most 10 000 prompts, the oldest (`truncated` when cut, ADR-086 §2)
- Endpoint: `POST /v1/tasks/{task}/prompts/{event}/withdraw`
  - Right: task:write
  - Request → Response: `{}` → `{state:"withdrawn"|"withdrawing"}`; only the prompt's author (`403 forbidden`), only a prompt in the queue (`409 version_conflict`), `409 peer_outdated` when the device holding it has not announced `prompt.withdraw` - §4.6.4
- Endpoint: `POST /v1/tasks/{task}/close`
  - Right: task:write
  - Request → Response: `{}` → task (`closed`; all sessions `stopping`)
- Endpoint: `POST /v1/tasks/{task}/model-consent`
  - Right: task:write
  - Request → Response: `{}` → `{task_id,model_consent:true}`: the task may use DFX access while its owner's own access is used up (card `quota_choice`); delivered as `model_consent` with the task's sessions in the device state; audit `task.model_consent` (KOR-50, ADR-081 §5)
- Endpoint: `PUT /v1/tasks/{task}/placement`
  - Right: task:write
  - Request → Response: `{device_id:uuid|null,vm_id:string|null}` → task: changes the chosen device/VM (`null` = automatic) for the waiting and later main sessions; same checks as `POST /v1/tasks`; audit `task.placement` (ADR-075 §6; a `POST /v1/tasks` with a device writes the same row, and the hub honours a stored choice only while that row's actor holds the role `operator`, rule E-78)
- Endpoint: `PUT /v1/tasks/{task}/fields` **(new, KOR-77)**
  - Right: task:write
  - Request → Response: `{status?,urgency?,assignee_id?:uuid|null,topic_id?:uuid|null}` (at least one) → `{task}`: the ticket fields of ADR-107 §5; `completed` closes the task as `POST /v1/tasks/{task}/close` (audit `task.close`), `todo`/`inProgress` on a closed task reopen it without an agent (state `idle`);
    a value outside its list, a user that is no active member of the organization or a topic without a `topic.profile` in its org scope is `400 request_invalid` with the pointer; audit `task.fields` with the changed values.
    The fields are an extension point of the hub (`agent_hub/<area>/task_fields.py:FIELDS`, ADR-906): an area registers the fields of its columns, each with its form check, its check against the stored data, its audit value, whether a change notifies the watchers, what a move to another topic does to it and the feature it belongs to; the four fields here are the entries of the tasks area.
    A name the hub does not take is refused at the body (pointer `""`), a value of another JSON type than its field's and a field whose feature is off (§4.1) at the field.
    With work management on (§4.6.7) the route also takes `status_id` and `resolution_id`, `status` is the category of a status ("the default status of that category"), and a status change under an own workflow needs a transition whose conditions hold (`409 conflict`, `detail.reason` `transition` or `condition`)
- Endpoint: `POST /v1/tasks/{task}/links` **(new, ADR-455)**
  - Right: task:read on both tasks and task:write on either (INDEX rights `task:read`, `task:write`)
  - Request → Response: `{link_id,to_task_id,kind,direction?}` (`kind` `relates`, `blocks` or `duplicates`; `direction` `out`, the default, stores the link from `task` to `to_task_id`, `in` from `to_task_id` to `task`, e.g. "task is blocked by X" written from the task's side) → `{link}` (`task_link`, seen from `task`):
    both tasks lie in one organization and are readable by the caller (`404 not_found` otherwise, also for an unknown task), the caller writes either of them (`403 forbidden` otherwise); the same task or an unknown kind or direction `400 request_invalid` with the pointer;
    a repetition with the same `link_id` and fields answers the stored link, other fields `409 id_conflict`, the same pair and kind under another ID `409 conflict`, also the reverse pair (`relates` reads the same from both tasks, mutual `blocks` or `duplicates` contradict each other);
    a new link to or from a task that holds 1000 links already `413 quota_exceeded` with `detail.quota {scope:"task",limit,used}`, so the list below is never cut; audit `task.link {link_id,kind,other_task_id,direction}` on **each** of the two tasks
- Endpoint: `GET /v1/tasks/{task}/links` **(new, ADR-455)**
  - Right: task:read
  - Request → Response: → `{links:[{link_id,from_task_id,to_task_id,kind,created_by,created_at,direction}]}`: the task's links in both directions (`direction` `out`: the task is `from_task_id`, `in`: `to_task_id`), newest first (`created_at`, then `link_id`, both descending), only those whose other task the caller reads, at most 1000 (the newest); read log `read.task.links`
- Endpoint: `DELETE /v1/tasks/{task}/links/{link}` **(new, ADR-455)**
  - Right: task:read on `task` and task:write on either task of the link (INDEX rights `task:read`, `task:write`)
  - Request → Response: → `{link_id}`; `task` must be one of the link's tasks and readable (`404 not_found` otherwise, also for a link that is gone), `403 forbidden` without write access to either; audit `task.unlink` on each of the two tasks
- Endpoint: `POST /v1/sessions/{session}/control`
  - Right: task:write
  - Request → Response: `{action:"interrupt"|"stop"}` → `{}`; the hint `session.control` may be lost, so neither action depends on it (CONTROL-DELIVERY): `stop` moves a session with a device to `stopping` at once (every reconcile of the device stops it), an `interrupt` of a `working` session stays in the device state (`interrupt_at`) while the turn it was sent to lasts
- Endpoint: `POST /v1/sessions/{session}/orchestrator`, `GET` the same
  - Right: owner (browser session of the task owner only)
  - Request → Response: the session as the user's main orchestrator on DFX hardware (KOR-57, ADR-082 §6): request → `{session_id,device_id,available,reason,requested_at,pairing}`, `409 orchestrator_unavailable`; `11-agent-access.md` §4 and §11
- Endpoint: `GET /v1/sessions/{session}`
  - Right: task:read
  - Request → Response: → session incl. transitions, usage, device, vm, parent, children and `undelivered_control {action,at,since,reason}` (null without one): a stop or interrupt that has not taken effect two online windows of a device (60 s by default) after the hub accepted it, `reason` `device_offline` or `not_carried_out` (CONTROL-DELIVERY);
    `device_online` (whether the session's device is online now, null without one; TASK-SESSION-FACTS); and `subscriptions {access, current: {subscription_id, owner_id, primary}|null, served: [{subscription_id, owner_id, primary, first_at, last_at, requests, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, tokens, token_share}], unattributed_tokens, decision}` (ADR-103 §5;
    `decision` ADR-818 §8, only in this answer: why the session runs on its model access - the newest row of `hub.access_decision` for it, null for a session the hub never decided for:
    `{seq, trigger, decided_at, applied, kind, source, wait, reason, chosen, most_free, in_flight, candidates}` with `chosen` the subscription of the organization it was placed on (else null, also on the owner's own subscription;
    for a session pinned to a further program's family on its organization's record, ADR-1882 as amended, whose log row keeps no `source` so that the end of an outage never counts it, `source` is `shared` and `chosen` that record without a figure, named only where the reader may see it), `most_free` whether the session runs on it (it was eligible and the order has no wait),
    it had a figure and no eligible candidate ranked before it (false for a session that keeps its subscription while another became freer, and for a session that waits on a used-up one),
    `in_flight` false for every decision since the amendment of 2026-12-16 of ADR-818 (before it: whether the penalty of the starts in flight put a freer candidate behind the chosen one)
    and `candidates` every other one the decision looked at, the eligible ones first in the order of the choice (the figure descending; at an equal figure the fewest placements, then the key;
    then those without a figure by the fewest placements), each `{source: own|shared|file, subscription_id? | label?, eligible, reason, free_percent, measured_at, placements, rank, until}` - `own` the owner's own subscription, listed without a name while the walk compared it or excluded it as refused (`blocked`) or needing a login (`token`).
    `free_percent` and `rank` of an eligible candidate are its selection figure, the share left of its 5-hour window times the share left of its week, unrounded (ADR-818 §3); of an excluded one the figure "net free" of `GET /v1/me/subscriptions/summary`; `placements` the sessions placed on it since that reading, which only break a tie; no client computes a figure.
    A subscription carries its name only where the pages show it to the reader - `subscription_id` for the reader's own record and for one the list of `GET /v1/me/subscriptions` shows the reader (ADR-703, ADR-788),
    `label` of a token file for an active member of the session's organization while the platform log grants it the operator's subscriptions (as `GET /v1/orgs/{org}/quotas`) - and is listed without one otherwise; never an owner or a sealed name;
    `agent_hub.models.explain`): every Claude subscription record that served the session from `hub.subscription_usage`, the latest use first (times exact to five minutes, `token_share` of the session's tokens), `current` the one of the latest use while `access` (the session's `model_access`) is `subscription` and the session has not ended, else null,
    `unattributed_tokens` the session's tokens no subscription row holds; record IDs and figures only, never a name or a token
- Endpoint: `GET /v1/tasks/{task}/logs/{object}` / `GET /v1/tasks/{task}/logs/{object}/chunks/{index}` **(new, KOR-43)**
  - Right: task:read
  - Request → Response: → `{manifest,sig,created_at,completed_at}` / `{ct}` of a **complete log** of the task (output of a `test.run` or a long work VM job, ADR-080 §3, `04-crypto.md` §4.12); read log `read.task.log` / `read.task.log.chunk`; a context object, an upload in progress, another task's log or a missing chunk is `404 not_found`
- Endpoint: `PUT /v1/workgroups/{wg}/attachments/{object}/chunks/{index}` **(new, ATT-01)**
  - Right: task:write
  - Request → Response: `{ct}` (one sealed chunk of a file attached to a prompt, 29 B – 1 MiB + 28 B, `04-crypto.md` §4.14; index 0–31; the body may use the 4 MiB batch limit) → `{replayed}` (ADR-109 §3): the first chunk creates the object (`uploading`) for the workgroup and the caller, another workgroup or user under the same ID is `409 id_conflict`;
    identical bytes again `replayed: true`, other bytes at a stored index or a new chunk after the commit `409 id_conflict`.
    Quota (`413 quota_exceeded`, `detail.quota {scope:"org",limit,used}`): `AGENT_HUB_ATTACHMENT_ORG_BYTES` for every attachment of the organisation (serialised per organisation); the index bound and the chunk size keep one object within the sealed size of a 32 MiB file.
    Audit: the generic `request.write` (ADR-063 §1)
- Endpoint: `POST /v1/workgroups/{wg}/attachments/{object}/commit` **(new, ATT-01)**
  - Right: task:write
  - Request → Response: `{chunks,size,digest}` → `{completed_at,replayed}`: the caller's upload of the workgroup (`404 not_found` for another workgroup or none, `403 forbidden` for another uploader) becomes `complete` when `chunks` is the number of stored chunks with the indexes `0..chunks-1`,
    `size` their sealed bytes and `digest` the digest over their SHA-256 in index order (`400 request_invalid` at the field); audit `attachment.stored {chunks,size}`; the same values again `replayed: true`, other values after the commit `409 id_conflict`.
    An upload without a chunk for 6 h is removed (job `attachments.expire`; its rows move to `attachment_object_removed` / `attachment_chunk_removed`, E-66)
- Endpoint: `GET /v1/workgroups/{wg}/attachments/{object}/chunks/{index}` **(new, ATT-01)**
  - Right: wg:read
  - Request → Response: → `{ct}` of a chunk of a **complete** attachment of the workgroup; read log `read.workgroup.attachment.chunk`; an upload in progress, an object of another workgroup or a missing chunk is `404 not_found`.
    Name, media type and content are known only to readers of the prompt that names the object
- Endpoint: `GET /v1/tasks/{task}/contexts`
  - Right: task:read
  - Request → Response: → `{contexts:[{object_id,session_id,author_id,epoch,chunks,size,digest,created_at,completed_at}]}`: the complete context checkpoints of the task (metadata only, newest first as in §4.6.3, at most 1000); uploads in progress are never listed (ADR-072 §5)
- Endpoint: `GET /v1/orgs/{org}/attention`
  - Right: org:member (rows of readable workgroups only)
  - Request → Response: `?category=needs_decision|blocked|working|done&mine=1&since=&before=&limit=` (KOR-39, ADR-076) → `{items:[{task:task_row,attention:attention_row}],next_before}`;
    `category` required, or instead `overview=working|waiting|no_agent` (the open tasks of one number of the start page: `working` = category `working`, `waiting` = `needs_decision`, `no_agent` = `blocked` and `done` without `done/closed`;
    contracts/changes/HOME-COUNTS.md), or `situation=answer|person|merge|decision|stuck|result|todo|working|closed` (HOT-53, ADR-387 §3: the open tasks of one tile of the start page, `agent_hub.attention.derive.SITUATIONS` – `answer` = `needs_decision/question|approval`, `person` = `needs_decision/assigned`, `merge` = `needs_decision/merge`, `decision` = every other `needs_decision`,
    `stuck` = `blocked`, `result` = `done` without `done/closed` and `done/unstarted`, `todo` = `done/unstarted`, `working` = `working`; `closed` = the closed tasks, with `since` those finished since then), two of them together `request_invalid`; order `since ASC, task_id ASC` for `needs_decision` and `waiting` (longest waiting first), else `since DESC, task_id DESC`; `limit` default 50, max 100;
    `mine=1`: the records that wait for the caller (`waits_for`, §4.6.0); `since` (RFC 3339): only records that entered their category at or after it
- Endpoint: `GET /v1/orgs/{org}/attention/summary`
  - Right: org:member
  - Request → Response: `?since=` → `{needs_decision,needs_decision_mine,blocked,working,done_since,closed_since,open_working,open_waiting,open_no_agent,open_answer,open_person,open_merge,open_decision,open_stuck,open_paused,open_result,open_todo,open_total}` (counts over the readable workgroups;
    `done_since` counts `done` records with `since` ≥ the parameter, default the last 24 h – a closed task's `since` is its close, by a person, the system or its agent (HOT-53) –, `closed_since` the closed part of it, "Finished today"; `open_working`/`open_waiting`/`open_no_agent`: the open tasks by the overview of the start page, every task not `closed` in exactly one of them;
    `open_answer` … `open_todo` and `open_working`: the same tasks by situation, the tiles of the start page, every task not `closed` in exactly one of them, ADR-387 §3; `open_total`: every open task, the sum of the situations, HOME-TOTALS)
- Endpoint: `GET /v1/me/attention/summary`
  - Right: user
  - Request → Response: `?since=` (HOME-TOTALS, rule E-58) → `{total, orgs:[{org_id, summary}], subscription_requests}` (`subscription_requests`: the caller's subscriptions that ask their owner to act - own records the hub verifies whose need names a blocker, and for the holder of the role `operator` the unreadable token files of granted organizations;
    counted by the hub, owner rule 2026-12-10): `summary` is the answer of `GET /v1/orgs/{org}/attention/summary` for every org the caller is an active member of, newest org first as in `GET /v1/me`;
    `total` every counter summed over them – the start page's tiles, their sum and "Finished today" over every organization of the user, computed by the hub and shown by the web client and `status --overview` as they are
    (while the web client's feature `start_net_free` is on, its start page shows them as numbers without tasks, each a link to the sub-page of its situation, which shows its numbers as well, 06-web.md §4.0, ADR-1189 §5 and §9)
- Endpoint: `GET /v1/orgs/{org}/people/agents`
  - Right: org:member (open tasks of readable workgroups only)
  - Request → Response: `?after=&limit=` (KOR-52, ADR-095 §5) → `{people:[{owner_id,agents,needs_decision,blocked,working,subagents_active}],next_after}`: per responsible person (task owner) the number of open main agents (tasks not `closed`), of those waiting for a decision, stuck and running (attention category) and the active subagents;
    the caller's row first, then by `owner_id` (`after` continues after that owner); `limit` default 50, max 100; a person without open main agents is not listed
- Endpoint: `GET /v1/orgs/{org}/main-agents`
  - Right: org:member (rows of readable workgroups only)
  - Request → Response: `?owner=&before=&limit=` (KOR-52, ADR-095 §5) → `{items:[{task:task_row,attention:attention_row|null}],next_before}`: the open main agents (tasks not `closed`) of `owner` (required), `last_activity_at DESC, task_id DESC`; `limit` default 50, max 100
- Endpoint: `GET /v1/orgs/{org}/session-starts` **(new, ADR-715)**
  - Right: org:member (tasks and sessions of readable workgroups only)
  - Request → Response: `?task=` → `{generated_at,tasks:[{task:task_row,pinned_at,creator}],more,sessions:[{session_id,task_id,parent_session_id,model_id,created_at}],sessions_cut,totals:{sessions,models:[{model,count}]}}` (`totals`: the head's figures, counted by the hub over every session of the listed tasks, also the cut ones; owner rule 2026-12-10): who started whom in one read.
    The tasks that have a session – open, closed within 24 hours, or pinned by the caller; with `task` only that task (`404 not_found` when the caller cannot read it or it has no session) – pinned first (newest pin first), then `last_activity_at DESC, task_id DESC`, at most 200 (`more` counts the rest);
    `creator` (`{kind: user|agent, id, session}`) of a task a session captured with `person.request` is the person it acted for (the task's owner, `user`) with the asking session, else the author of the task's first `task.meta` written by a user or an agent with, for an agent, the orchestrator session it is bound to; `session` only when the caller reads its workgroup, else null;
    null without either, looked up for the listed tasks only; the sessions of the listed tasks oldest first, at most 5000, taken task by task in the list's order, so a cut (`sessions_cut`) leaves out the last tasks' sessions.
    Structure only, no content; read log `read.org.session_starts`
- Endpoint: `PUT /v1/tasks/{task}/watch` / `DELETE /v1/tasks/{task}/watch` **(new, ADR-906 §9, WM-16a; feature `work_management`)**
  - Right: task:read
  - Request → Response: `{}` / – → `{task_id,watching}`: the caller watches a task it reads, or stops (`404 not_found` for a task the caller cannot read, as for an unknown one); stored on the hub (`hub.task_watcher`); a repetition changes nothing; stopping ends the watch (`ended_at`, `ended_by`, the row stays, E-66), watching again adds a row.
    Watching is for the members of the workgroup: a caller who reads the task without being an active member with access to its workgroup (a support person, ADR-096) is `403 forbidden`.
    A task has at most 200 open watches: one more is `413 quota_exceeded` with `detail.quota {scope: task, limit, used}`.
    Audit `task.watch {user_id, source: manual}` / `task.unwatch {user_id}` on the task.
    **Automatic watchers** (the same table, `source` `creator`, `assignee`, `mention`): the creator of a task, each person a task is assigned to (at its creation by `POST /v1/tasks` or by an accepted `person.request` of a session, §9, and by `PUT /v1/tasks/{task}/fields`) and each person named as mentioned watch it from that moment,
    with the audit row `task.watch` of the act's actor (for `person.request` the asking session; the task's owner counts as its creator) – only a person who reads the task, never a person who stopped watching it themselves (watching again by choice lifts that), and beyond the bound the automatic watch is left out, so the act that caused it never fails.
    While the feature is off no watcher row is written for anybody
- Endpoint: `GET /v1/tasks/{task}/watchers?before&limit` **(new, ADR-906 §9, WM-16a; feature `work_management`)**
  - Right: task:read
  - Request → Response: → `{watchers:[{user_id,since,source}],next_before,total}`: the open watchers who read the task at that moment (ADR-906 §12, invariant 2: a watcher who lost access is neither listed nor counted, and counts again with the access), newest first (`since`, then the row's ID, both descending), `limit` 1–200 (default 50) with the cursor of the other lists;
    `total` is the hub's count of the whole list, the same on every page; `source` one of `manual`, `creator`, `assignee`, `mention`, `rule`; read log `read.task.watchers`
- Endpoint: `POST /v1/tasks/{task}/watchers` **(new, ADR-906 §9, WM-16a; feature `work_management`)**
  - Right: task:write
  - Request → Response: `{user_id}` → `{task_id,user_id,watching:true}`: another person watches the task (`source` `manual`, audit `task.watch` with the caller as actor); the person is an active member with access to the task's workgroup, else `400 request_invalid` at `/user_id`; a repetition changes nothing; the bound of 200 as above;
    `404 not_found` for a task the caller cannot read, `403 forbidden` for a reader without `task:write`
- Endpoint: `POST /v1/tasks/{task}/mentions` **(new, ADR-906 §9, WM-16a; feature `work_management`)**
  - Right: task:write
  - Request → Response: `{event_id,user_ids:[…]}` (1–20) → `{mentioned,skipped}`: the client that stored a text of the task names whom it mentions, because the hub cannot read the sealed text.
    `event_id` is an event of this task that the caller wrote (the person of an agent author is its user, ADR-082) of the kind `prompt`, `whiteboard.entry` or `whiteboard.edit`; anything else is `400 request_invalid` at `/event_id`.
    A named person who reads the task is stored once per event (`hub.task_mention`, audit `task.mention {event_id,user_id}`), watches the task (`source` `mention`) and is told `task.mentioned` once (§4.9) – a repetition stores and tells nothing again; a named person who does not read the task is answered in `skipped` and gets nothing.
    Both lists are in the order of the request.
    In the sealed text a mention is written `@[<name>](user:<user id>)`; the hub never sees it.
    `404 not_found` for a task the caller cannot read, `403 forbidden` for a reader without `task:write`
- Endpoint: `GET /v1/tasks/{task}/worklogs?before&limit` **(new, ADR-906 §9, WM-16b; feature `work_management`)**
  - Right: task:read
  - Request → Response: → `{worklogs:[work_log],next_before,time}`: every work log of the task, live and voided, newest first (`created_at`, then the log's ID, both descending), `limit` 1–200 (default 50) with the cursor of the other lists; `work_log` `{worklog_id,user_id,started_at,seconds,created_at,created_by,voided_at,voided_by,replaces_id}`;
    `time {original,remaining,spent}` of the task (§4.6.10); read log `read.task.worklogs`; `404 not_found` for a task the caller cannot read
- Endpoint: `POST /v1/tasks/{task}/worklogs` **(new, ADR-906 §9, WM-16b; feature `work_management`)**
  - Right: task:write
  - Request → Response: `{worklog_id,started_at,seconds,user_id?,adjust?,remaining_seconds?,replaces_id?}` → `{worklog,time}`: work logged on the task (§4.6.10): `seconds` 60–604800, `started_at` in the years 1900–2999, `user_id` whose work (default the caller, and for an edit the person of the replaced log, so an admin's correction stays that person's work;
    another person: an admin of the organization, `403 forbidden` otherwise;
    the person is an active member with access to the task's workgroup, else `400 request_invalid` at `/user_id`), `adjust` `auto` (default) | `set` (with `remaining_seconds`, 0–999999999, and only with it: `400` at `/remaining_seconds`) | `leave`, `replaces_id` the live log of this task the new one corrects (it is voided in the same transaction;
    another task's or an unknown one `400` at `/replaces_id`, a voided one `409 conflict` `detail.reason: voided`).
    A repetition of `worklog_id` with the same values changes nothing; other values are `409 id_conflict`.
    The 2001st live log of a task is `413 quota_exceeded` `{scope: task, limit, used}`.
    Audit `task.worklog`; the task's frame is sent, its last activity stays
- Endpoint: `POST /v1/tasks/{task}/worklogs/{worklog}/void` **(new, ADR-906 §9, WM-16b; feature `work_management`)**
  - Right: task:write
  - Request → Response: `{remaining_seconds?}` → `{worklog,time}`: the live log is voided (`voided_at`, `voided_by`; the row stays, E-66); the remaining estimate stays unless `remaining_seconds` names it; another person's log needs an admin of the organization (`403 forbidden`); a log of another task or none is `404 not_found`, a voided one `409 conflict` `voided`.
    Audit `task.worklog_void`
- Endpoint: `GET /v1/tasks/{task}/todos?after` **(new, pull-request-records.md "The to-do list of a task"; feature `task_todos`)**
  - Right: task:read, and a member of the task's organization (support under a workgroup release gets `404 not_found`)
  - Request → Response: → `{todos:[task_todo],next_after,open_todos}`: 50 to-dos of the task by position after `after` (the `next_after` of the page before; null at the end), one range of `task_todo_item_position`, and the count of open to-dos the task keeps;
    `task_todo` `{id,task_id,position,origin,record_id,finding_position,pull,session_id,created_by,created_at,state,state_at,done,dropped_by}` with `pull {repo,number}` and `done {repo,number,head_sha,session_id,by}` (repositories as `owner/name`);
    the texts stay sealed (`task.todo`, or the `operation.params` of a session's `task.todo_add`, `ref` = the to-do); read log `read.task.todos`; `404 not_found` for a task the caller cannot read
- Endpoint: `POST /v1/tasks/{task}/todos` **(new, pull-request-records.md; feature `task_todos`)**
  - Right: task:write, and a member of the task's organization (`404 not_found` otherwise)
  - Request → Response: `{todo_id}` → `{todo,open_todos}`: a person's to-do (origin `person`) at the end of the list; `todo_id` is the `ref` of its sealed `task.todo` the client stores; an existing ID `409 conflict` `todo_exists`, the 201st open to-do `413 quota_exceeded` `open_todos_limit`; audit `task.todo_add`
- Endpoint: `POST /v1/tasks/{task}/todos/{todo}/done` / `POST /v1/tasks/{task}/todos/{todo}/drop` **(new, pull-request-records.md; feature `task_todos`)**
  - Right: task:write
  - Request → Response: `{repo,number,head_sha}` / `{}` → `{todo,open_todos}`: an open to-do done by a pull request at its head, or dropped naming the caller (only a person drops a to-do);
    the pull request is one of a listed and coordinated core repository of the organization (another repository `404 not_found`, also one the hub reads only for the overview, ADR-1516 section 2);
    a to-do that is not open `409 conflict` `todo_state`, one of another task `404`; the row stays; audit `task.todo_done` / `task.todo_drop`;
    done only by a pull request of the task (its `hub.core_pull` row names the task as responsible; otherwise `404 not_found` `pull`) at the head that row keeps (otherwise `409 conflict` `head`); both routes for members of the task's organization only (`404 not_found` otherwise)
- Endpoint: `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/todos?before` **(new, pull-request-records.md; feature `task_todos`)**
  - Right: org:member
  - Request → Response: → `{todos:[task_todo],next_before}`: the to-dos the pull request left, newest first, 50 a page (`before` the ID of the last to-do of the page before), one range of `task_todo_item_pull`; members only, also for a public repository; read log `read.org.pull_todos`;
    a repository that is not a listed and coordinated core repository of the organization `404 not_found` (ADR-1516 section 2)
- Endpoint: `PUT /v1/tasks/{task}/pin` / `DELETE /v1/tasks/{task}/pin` **(new, ADR-715)**
  - Right: task:read
  - Request → Response: `{}` / – → `{task_id,pinned_at}`: the caller's pin of a task it reads (`404 not_found` otherwise), stored on the hub (`hub.task_pin`, rule E-50); a repeated pin keeps its time; removing a pin ends it (`unpinned_at`, the row stays, E-66) and removing a missing one changes nothing; audit `task.pin` / `task.unpin` on the task

Task rows carry `analysis` (`{scope,since,until}` of an analysis task, null otherwise; ADR-097 §1).

`POST /v1/tasks` takes `orchestrator: true` for the user's hosted orchestrator (ADR-320, ADR-763,
11-agent-access.md §11a): only in the user's private organization (`409 orchestrator_unavailable`, `not_private`),
exactly one per user (`409 orchestrator_unavailable`, `exists`, while the user has one, whatever the state of its task;
the creations of one user are serialised), never captured or with `analysis` (`400 request_invalid` `/orchestrator`);
the task gets the built-in profile `orchestrator`, which is never changed.
`GET /v1/me/orchestrator` (`user`) answers `{orchestrator: null | {task_id, number, org_id, wg_id, task_state,
created_at, session, agent, status}, orchestrators: [...]}`: `orchestrator` is the user's hosted orchestrator, also
when its task is closed; `orchestrators` holds the same entry while its task is not closed, else nothing (for the web
client of ADR-432 §7 during a rollout); `number` is 1 for one created since ADR-763 (an older one keeps its number); `agent` carries `last_used_at`; `status` is the state the hub
computes (`{phase, step, since, reason, until, resumable, prompt_waiting}`, ADR-320 §1a; `closed` is `resumable`: a
prompt reopens the task - not a prompt with `running_only`, e.g. a Telegram text, §4.6.3).
The orchestrator's conversation may also run over the user's own Telegram bot (ADR-706): the record `telegram_bot` and
`GET /v1/me/telegram` (§4.8), the device request `telegram.link` (§4.10), `PUT /v1/device/telegram/{owner}` (§6.1),
the guest route `.../orchestrator/telegram` (§7.1) and the prompt body's `channel` (§10).

**Captured tasks (KOR-77, ADR-107, E-41).**
`POST /v1/tasks` with `events:[task.meta]` alone captures a task without
an agent: no session and no scheduler decision, state `idle`, answer `session: null`, audit `task.create` with
`captured: true`; `analysis` needs the prompt (`400`).
Both forms take `urgency` (`low`, `normal` default, `high`,
`urgent`), `assignee_id` (an active user member of the organization, a person or an agent account) and `topic_id` (the
`ref` of a `topic.profile` event of the organization), checked like `PUT /v1/tasks/{task}/fields`; a repetition must
name the same values.
Task rows carry `status` (`todo`, `inProgress`, `completed`; closed ⇔ completed), `urgency`,
`assignee_id` and `topic_id`.
The first prompt of a captured task (`POST /v1/tasks/{task}/prompts`) creates its main
session, and every prompt that starts a new main session moves `todo` to `inProgress`.
**Started without a prompt
(ADR-544, KONZEPT E-56):** `events:[task.meta]` with `start: true` creates the main session and its scheduler decision
as for a prompt (state `scheduling`/`starting`, `inProgress`, no `captured` in the audit); Claude Code starts without a
first prompt and waits in `prompt_delivering` for the person of the window, which the watchdog does not take for a
stalled delivery while no prompt of the queue is routed to it (without a terminal on it the runner suspends it
after the idle time, ADR-544); `start` with a prompt, an analysis or for the hosted
orchestrator is `400 request_invalid` at `/start`; a repetition with `start` of a task without a main session (a
captured one) is `409 id_conflict`.
`GET /v1/workgroups/{wg}/tasks`
filters by `status`, `urgency`, `assignee` and `topic` (an ID or `none`), and by `mine` ("My tasks", below).
Every task row names `monitor_state` (ADR-940 section 8) for a task that has a monitor: its state as
`GET /v1/tasks/{task}/monitor` names it (`off` for a closed task), read in the row's own statement (one LEFT JOIN on
`hub.monitor` and the mode); absent for a task that never had the mode monitor.
Every change of a monitor's state publishes the `task` frame with the new `monitor_state`.
Title, description, GitHub organisation and
repository are sealed in `task.meta` (§10), topic names in `topic.profile`.

**Jira-like tickets (ADR-455).**
`POST /v1/tasks` takes `imported: true` for a captured task from a bulk import (only
with `events:[task.meta]`, else `400 request_invalid` `/imported`; a repetition names the same value, else
`409 id_conflict`).
The audit row `task.create` of every new task carries the initial `urgency`, `assignee_id` and
`topic_id` (null without one) and `imported: true` for an imported task - the first entry of the task's history.
The
history of a task is `GET /v1/orgs/{org}/audit?task=<id>&action=task` (§4.11: a member reads the rows of the
workgroups the member reads; the task's own actions `task.create`, `task.fields`, `task.close`,
`task.link`/`task.unlink` – the `event.append` rows of its events carry the task's ID as well, but the clients do not
read them for the history) joined in the client with the task's verified `task.meta` and `task.fields` events
(`GET /v1/scopes/{wg}/events?kinds=task.meta,task.fields&task=<id>`), which name the changes of the sealed fields.
Links between tasks are the three routes above
(`hub.task_link`, 02-data-model.md §2.4); custom fields, labels and saved views are the sealed kinds `topic.fields`,
`task.fields`, `label.profile` and `view.profile` (§10).
An older hub answers the link routes `404` and refuses the
kinds (`kind_not_allowed`).

**Task dashboard (KOR-77, ADR-108).**
`GET /v1/orgs/{org}/tasks/counts` (org:member, audit read
`read.org.tasks.counts`) `?state=&status=&urgency=&assignee=&topic=&wg=` → `{by_status:{todo,inProgress,completed},
by_urgency:{low,normal,high,urgent},total}` over the tasks of the workgroups of the organization the user can read
(`wg`: one of them; an unreadable one `404`), with the filters of `GET /v1/workgroups/{wg}/tasks`; the counters per
status ignore `status` and those per urgency ignore `urgency` (facets), `total` applies both.
Since #2196 (ADR-108 section 1b, inventory V67) a counter request without `assignee`, `topic`, `mine`, `query` and `group` reads the counts the hub keeps as tasks change (`agent_hub.tasks.kept`), with the same answer; for a workgroup whose counts are still being built, and for those filters, the hub reads every task as before.
`GET /v1/orgs/{org}/tasks/counts/status` (org:member, audit read `read.org.tasks.counts.status`; contracts/changes/KEPT-COUNTS.md) → `{job: {attempts, failed_at, error, marked}, workgroups: [{wg_id, state, generation, built, started_at, ready_at, checked_at, drifts, drift_at}]}`.
It is the state of the job `tasks.counts` and of the kept counts of each workgroup of the organization the caller reads (at most 1,000, in the order of their IDs), `building` or `ready`; `marked` counts the tasks of those workgroups written since the job's last round, up to 1,001.
The job's part names only its health (its failed steps in a row, the time and the class of the last failure), never a figure other tenants' writes move.
`GET /v1/me/tasks/counts` (user, audit read `read.me.tasks.counts`; HOME-TOTALS, rule E-58) takes the same filters
and gives the same answer over the readable workgroups of every organization the caller is an active member of except
the ones `exclude_org` names (repeated, 1-100 IDs, `400 request_invalid` `/exclude_org` otherwise; the organizations
a client does not list, an unverified log or one a saved view did not choose; a client that lists every organization
of the user names none, so any number of organizations fits the address), or with `wg` (repeated, 1-100 IDs;
`400 request_invalid` `/wg` for more, a malformed ID or together with `exclude_org`) over exactly these workgroups,
the ones a saved view chose in one or several organizations or, beyond 100 organizations left out, the listed ones
(each readable by the caller in an organization of its active memberships, an unreadable one `404`): the dashboard's
counters over the organizations or workgroups a client lists, counted once by the hub instead of added up by a
client.
Both routes take `people=1` (only while the feature `work_management` is on; any other value `400 request_invalid`
`/people`): the answer then also holds `people {items:[{person_id, open, active}], complete}`, the open tasks (status
`todo` or `inProgress`) per responsible person - the task's person, else its owner, an ID of an agent read as its user
(`agent_hub.tasks.people`) - over the same workgroups and filters, `active` those of them in state `starting` or
`working`; the most open tasks first, at most 200 people (`complete` false beyond; contracts/changes/TASKS-BY-PERSON.md).

**The query language (ADR-906 §6, work package WM-10; only while the feature `work_management` is on).**
`GET /v1/workgroups/{wg}/tasks`, `GET /v1/orgs/{org}/tasks/counts` and `GET /v1/me/tasks/counts` take `query`, the hub
part of a query: the JSON text (2–8192 characters) of a `query_tree` (`contracts/api/objects.json`)
`{where?, order?}`.
The hub never receives the text of a query or a name: the client parses the text, resolves every
name to its ID through the sealed profiles and sends the part over values the hub holds in clear; the rest it
evaluates itself over the rows the hub answers.
`where` is a node – `{and:[…]}`, `{or:[…]}`, `{not:…}` or one clause
`{field, op, value}` (`=`, `!=`, `<`, `<=`, `>`, `>=`), `{field, op, values:[…]}` or `{field, op, list:{fn, args}}`
(`in`, `not_in`) and `{field, op}` (`empty`, `not_empty`) – at most 8 nodes deep with at most 50 clauses and 100 values
of a list.
The fields are the hub's registry (`agent_hub/<area>/query_fields.py`, in `contracts/query/fields.json`;
the agent tool, which has no discovery, holds the same lists in `HUB_FIELDS` and `FUNCTIONS` of
`agent_platform.queryplan`, entered by hand by the package that adds a field or function, ADR-906 §6):
`task` (a task ID or `{number:n}`, the handle `#n` in the organization of the row), `number`, `workgroup`, `topic`,
`status`, `priority` (the urgency; its codes compare in their order), `assignee`, `reporter` (the owner), the times
`created`, `updated` (the last activity) and `closed`, `state`, and `overview` and `situation` of the open tasks.
A
value is what the field's kind takes: an ID, a code, an integer, and for a time a calendar day `YYYY-MM-DD` (years
1900–2999), an instant in the API's time form (an instant of the calendar in the same years; one outside them,
or a text such as `2026-02-31T00:00:00.000Z`, is refused at the value's pointer), `{duration:"-7d"}` (now moved by it: `d` and `w` move the wall clock,
`h` and `m` the instant; at most five digits) or a function `{fn, args?}`: `currentUser` for a person, and for a time
`now`, `startOfDay`, `endOfDay`, `startOfWeek`, `endOfWeek` (Monday to Sunday), the four of a day or week each with an optional duration that
moves now first; an end is the first instant after the day or week.
The list function `linkedTasks(task[, kind])`
(`kind` `relates`, `blocks` or `duplicates`) stands after `in` and `not_in` of `task` and answers the tasks linked to
the named one in either direction; a task the caller cannot read is answered like one that does not exist (an empty
list).
The list function `watchedBy(user)` (work package WM-16a; ADR-906 §9) stands there too and answers the tasks
of the person's open watches, a task only while the person reads its workgroup - what the watcher list of each task
answers (§4.6); `task in watchedBy(currentUser())` is the caller's own watching.
It selects only among the tasks of
the request, which the caller reads, so an unknown user, a user of another organization and a member without
watches all select nothing.
An argument of a function is a duration, a task, a code of the function's list or a person: a user ID, or
a function that answers a person and is given no arguments (`currentUser`), written like every function of a
tree - `{fn, args: []}`, `args` may be left out when empty - and resolved for the reader; nothing nests deeper.
The
sub-select of a list function names no task of the row and is run once per request; `overview` and `situation` are
read from the attention record of a task (`hub.task_attention`) once, whatever the number of clauses; every other
field is a column of `hub.task`, `linkedTasks` reads `hub.task_link` and `hub.task`, and `watchedBy` reads
`hub.task_watcher`, `hub.task` and the person's access (`hub.wg_access`, `hub.wg`, `hub.org_member`) - no field or
function reads another table.
A clause over a field without a value is false, also `!=` and `not_in`; `not` is the plain negation; `empty`
asks for the missing value.
A time compared with a calendar day is compared with that day of the reader: `=` on it,
`<` before its first instant, `<=` up to its last, `>` after its last, `>=` from its first.
`tz` names the reader's time zone - `UTC`, or the name of a zone of a region of the zone database
(`Europe/Zurich`, `Etc/GMT+2`; no other name it holds, such as `localtime`, `posixrules` or `US/Pacific`): the days of a query and the functions of the
reader's day are those of this zone, UTC without it (ADR-906 §12, invariant 15); `400 request_invalid` `/tz` for a
name out of form or one the hub's zone database does not list (the list of names, not the file system alone).
The hub and a client's machine may hold different
zone lists (different releases of the zone database): a client checks the name against its own list before it sends
it (the agent tool ends with `tz_invalid`), and a name the client holds but the hub does not is the same
`400 request_invalid` `/tz` - the hub never falls back to UTC for a name it was given.
The old names of the zone
database (`Asia/Calcutta`, `Europe/Kiev`) are such names: the zone list of the hub's image does not hold them
(ADR-906 §6, a known limit), and a client names the zone under its current name.
A test of the hub loads a named
zone, so a runtime without the zone database fails the tests, not every request.
The condition is one more filter beside `state`, `status`, `urgency`, `assignee`, `topic`, `overview` and `situation`,
on the list and on every counter (the hub has no default filter today; whether the `assignee` default of the
addendum of ADR-107, once built, applies to a request with a query is the open decision D-906-12 of ADR-906).
A time has the millisecond resolution of §1, while the tables hold microseconds: an instant in a condition is its
millisecond, the range `[i, i + 1 ms)` of stored times, compared like the range of a day, so the hub selects what a
client selects from the rows.
`order` of the tree – at most
three `{field, dir}` (`asc`, `desc`) over `number`, `priority`, `created`, `updated`, `closed` – orders the list, a time by its millisecond, a
task without a value after those with one in either direction, then the task ID descending; it replaces the parameter
`order`, which the request then must not name (`400 request_invalid` `/order`), and `next_before` is the cursor of
that order (a cursor of another order is `/before`, and so is every text that is no cursor the hub wrote: more than
256 characters, no base64url, no JSON, or JSON of another shape than `{id, k, o}` with an ID, the key values of the
order and its mark - the shape is checked before anything of it is used).
A counter request with an `order` is refused (`/query/order`).
The counters also take `group`, one of `workgroup`, `topic`, `status`, `priority`, `assignee`, `reporter`, `state`:
the answer then holds `groups {field, values:[{value, count}], complete}`, the tasks `total` counts per value of that
field (an ID or a code, null for the tasks without a value) from the same statement as the counters, the largest
count first, then the value; at most 200 values, `complete` false when there are more.
Every refusal of the tree is
`400 request_invalid` with the pointer of its place inside the parameter (`/query/where/and/1/value`).
Each statement
of a request that carries `query`, `tz` or `group` may take 10 seconds (a statement timeout of the database, local
to the request; the worst tree of the bounds takes below one second over 40,000 tasks, ADR-906 §6): one that takes
longer is stopped and the request refused with `413 quota_exceeded`, `detail.quota {scope: "query", limit, used}`
in milliseconds - never a `5xx`, and a request without those parameters is not bounded.
The bound is per
statement: a request runs several, so it can take a multiple of the 10 seconds before it is answered.
This timeout and the time it allows are open as a place under rule [E-87](../KONZEPT.md#e-87) until the owner decides or its repair is merged ([ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) sections 6 and 9).
It also ends
a statement that waits for a lock (while a migration holds one, for example): such a request is refused the same
way though its query costs nothing, and no lock timeout is set beside it.
Every request is answered
at the hub's own instant: a client that evaluates a part of a query itself takes its own now for that part, and
no parameter names the instant.
While the
feature is off the three parameters are no parameters of the routes: a route declares the query parameters that
belong to a feature (`query_features` of its declaration, ADR-906 §11), and the pipeline's check of §1 - an unknown
query parameter is `400 request_invalid` - leaves them out of the route's names, so they are refused before the
route runs, exactly like any name the route does not have: the same status and body, no audit row, whatever else
the request holds.
The parameter is a query parameter, so its 8192 characters are up to about 16 KB of a
percent-encoded request target; the hub's own server takes that (uvicorn, measured up to 60 KB), and a reverse proxy
in front of the hub must take a request line of that length as well.
Saved filters are the sealed kind
`filter.profile` (§10).
`GET /v1/workgroups/{wg}/tasks` also takes `order=urgency`: urgency rank descending (`urgent` first), then latest
activity, then task ID, with its own cursor.
`order=tokens|value|core_time|memory_peak|runtime|equivalent` (ADR-477
§4, §7) puts the largest consumption figure first, then the task ID; every row then carries `consumption {tokens,
value, core_time, memory_peak, runtime, equivalent}` (integers: tokens, comparison value in micro-USD, CPU core
milliseconds, memory peak in bytes, session runtime in ms, USD equivalent at market prices in micro-USD; CPU and
memory null when never measured, ordered after every measured one) and the cursor the figure.
Both routes take `overview=working|waiting|no_agent`: the open tasks of one of the start page's three groups, read
from the task's attention record (`agent_hub.attention.derive.OVERVIEW`:
`working`; `needs_decision`; `blocked` and `done` except `done/closed`); the counts answer `by_overview {working,
waiting,no_agent}` (ignoring the `overview` filter).
A captured task nobody started has the record `done/unstarted` (HOT-53; before: `done/idle`, re-derived by
`attention.recheck`) and counts as `no_agent`.
Both also take `situation=answer|person|merge|decision|stuck|result|todo|working` (HOT-53, as for
`…/attention`); the counts answer `by_situation {answer,person,merge,decision,stuck,result,todo,working}` (ignoring the
`overview` and `situation` filters) - the same numbers as the start page's tiles and `task overview`.
The counts also answer `by_work_state {merge,waiting,working,noagent,done}`, the five task states of the design DFX Work (contracts/changes/DFX-WORK-STATES.md), under the same filters as `by_situation`.
Every task with an attention record lies in exactly one of them (`agent_hub.attention.derive.work_state_of`): `merge` is the situation `merge`, `waiting` and `working` the rest of their overview, `noagent` the overview `no_agent` and `done` a closed task.
`done_today` is the part of `done` closed at or after the start of the reader's day in the request's `tz` (UTC without one, `agent_hub.tasks.days`).
Each `attention_row` names its state as `work_state`.
The list and both counts take `work_state=merge|waiting|working|noagent|done` and keep, or count, only the tasks of that state (`agent_hub.attention.read.work_state_clause`), so a list of one state holds exactly the tasks `by_work_state` counts for it.
`by_overview`, `by_situation` and `by_work_state` ignore the filter, as they ignore `overview` and `situation`; another value is `400 request_invalid` `/work_state`.
Each entry of `people` (`people=1`) also names `by_work_state`: the person's tasks that `open` counts, per state with the same mapping (a task without an attention record yet in none).
The list takes `done_today=<zone>` (`UTC` or a region's zone, the form of `tz`; also while `work_management` is off): only the tasks closed at or after the start of the reader's day in that zone (`agent_hub.tasks.read.DONE_SINCE_SQL`), exactly the tasks `done_today` counts for a counters request in the same zone; another value is `400 request_invalid` `/done_today`.

**My tasks (contracts/changes/MY-TASKS.md).**
`GET /v1/workgroups/{wg}/tasks`, `GET /v1/orgs/{org}/tasks/counts` and
`GET /v1/me/tasks/counts` take `mine=0|1` (the form of `…/attention`; any other value is `400 request_invalid`
`/mine`).
`mine=1` keeps, and counts, only the tasks the caller created or is assigned to: the task's `owner_id` or
its `assignee_id` is the caller or an agent account of the caller.
It combines with every other filter and order, and
the counters keep their facets.
The caller is the authenticated principal of the request, for an agent its user; the
query names no person, so it selects nobody else's tasks, and the rights of the three routes are unchanged – it only
narrows what the caller reads anyway.
The web client's "My tasks" and the agent tool's `task overview --mine` are this
filter; neither works out from a row whose task it is.

**Local sessions (E-47, removed by ADR-484).**
The hub takes no local session any more: `POST /v1/tasks` names no
`local_session` (an old client that sends it gets `400 request_invalid`), and `POST /v1/sessions/{session}/local`
and `/input` are gone.
Migration `0076_local_sessions_removed` ended every live local session `failed` with
`local_session_removed` and failed its task with that reason when it was the task's newest main session and nothing
else worked in it; a prompt starts such a task again on the platform.
The rows, transitions and events of ended local
sessions stay readable (the columns `local_session`, `local_seen_at`, `local_control` stay in `hub.session` as
history); session rows no longer carry `local_session`.

**Facts of tasks and sessions** (KONZEPT E-58, contracts/changes/TASK-SESSION-FACTS.md).
The hub computes what the
clients show of a task or session once (`agent_hub.sessions.rows`) and serves it with every task and session row (the
answers of the browser API and the `task` and `session` frames); web client and agent tool compute none of it.
A task
row carries `last_change_at` (`last_activity_at` or `state_at`, whichever is later), `runtime_ms` and `runtime_since`
(from `created_at` to `closed_at`: a closed task its whole runtime in ms, an open one its start, from which the
client's clock counts) and `actions` (by its state: none when closed; else `close`, `rename_agent`, `set_identity`,
`set_modes`, `set_profile` unless it is an analysis task or holds the built-in `orchestrator` (ADR-320 §3), `start_agent` while it has no main session; a client offers
an action only to a writer by its verified log).
A session row carries `running` (not `stopped`/`failed`), `controls`
(the actions of `POST /v1/sessions/{session}/control` it takes now: `interrupt` while `working`, `stop` until it begins
to end), `runtime_ms` and `runtime_since` (from `first_working_at`, else `created_at`, to `ended_at`; a `suspended`
session shows none), `effective_profile` (the profile it works with, ADR-094 §1; null without any) and `interrupted_at`
null once it ended.
These are no consumption figure: the consumption `runtime` (ADR-477) is the sum of the sessions'
lifetimes from `created_at`.
`GET /v1/tasks/{task}` adds `model_switch` (the newest audit row `session.model_switched`
of the task with `at`, `session_id` and its detail, null without one), `GET /v1/sessions/{session}` adds
`device_online` (the hub's presence of the session's device, null without one).
While the switch `urgency_quota_pause` is on (`src/agent_hub/features.json`), `GET /v1/tasks/{task}` also adds `urgency_hold`, the newest open hold of a live session of the task by the urgency rule (ADR-1148 §7), null without one.
It is `{session_id, urgency, threshold, variant, held_since, figure}`: the task's current urgency and its threshold, and `figure` `{free_percent, measured_at}` of the organization's figure in the variant of the hold as the hub stored it, null while the organization has none (`agent_hub.urgency.store.task_hold`).
The organization is the hold's, the session's own organization, also for a session of an admin's private organization held by the figure of an organization its owner is an active admin of (ADR-1907 section 8, while the switch `admin_private_accesses` is on): the figure shown is the private organization's, which counts that organization's subscriptions, and the figure at the hold stays in the row.
The job `urgency.sweep` computes that figure, in both variants, every 60 s (`hub.urgency_figure`), never at the request; it is the figure the rule judges by, at most about a minute old.
The answer never shows one computed five minutes ago or earlier (null then, as the rule then has none); `measured_at` is the time of its oldest reading.
The threshold is the one that decides the release, also after the urgency changed during the hold; the urgency and the threshold the session was held at stay in the row and the audit, and a task that is `urgent` now names no hold.
While the switch is off the field is absent.

Session rows (`GET /v1/tasks/{task}`, `GET /v1/sessions/{session}`, the `session` frame, the device API) carry `agent_path` (a subagent's
place below its main agent, the handle `#<task number>.<agent_path>`; null for a main session; KOR-52, ADR-095 §1)
and `context_restore`
(`restored`, `fallback` or null) and `context_reason` (closed list `common.json#/$defs/context_reason`): what the
runner reported for a main session that continued an earlier one (§4.6.3).
The user's agent reads all of this through
the same endpoints (`11-agent-access.md`, KOR-24 parity); continuing is `POST /v1/tasks/{task}/prompts`.

#### 4.6.0 Attention record (KOR-39, ADR-076)

Every task has one attention record (`hub.task_attention`, 02-data-model.md §2.4), derived by the hub from metadata
it already holds and refreshed at the end of every transaction that changes an input (task and session transitions,
prompts, operation states).
`attention_row` = `{task_id,category,reason,ref_kind,ref_id,since,seq,subagents_total,
subagents_active,updated_at,wait_until?,agent_state,since_kind,overview,situation,next_action,waits_for}`.
The last six
are what every client shows of the record, derived by the hub on every read from the stored record and the task's
owner (`agent_hub.attention.derive.served`, contracts/changes/ATTENTION-STATE.md; nothing of them is
stored, so a record of an older release reads with the same values, except a `done/idle` record of a task that never
had a session, written before HOT-53, which `attention.recheck` re-derives once as `done/unstarted`, `none`/`todo`):
`agent_state` the one state word of the task
(`working`, `result`, `question`, `merge`, `assigned`, `starting`, `failed`, `paused`, `closed`, `none`; 06-web.md
§4.0), `since_kind` the words of its "since" line, `overview` (`working`, `waiting`, `no_agent`) and `situation` (the
tiles of HOT-53) of an open task (both null for a closed one), `next_action` the next step a person may take (`answer`,
`approve`, `connect`, `assign`, `model`, `continue`, `consent`, `retry`, `urgency`; null: none but opening the task; a
`blocked/device_failed` task moves by itself, also with a device chosen by hand, rule E-78) and `waits_for` the person
it waits for (the person of `needs_decision/assigned`, else the task's owner; the filter `mine`).
A change of the
task's chosen device (`PUT /v1/tasks/{task}/placement`) sends the record again with a later `updated_at` (nothing of
the record depends on the chosen device since rule E-78).
Task rows of a `scheduling` task carry
`waiting_action` (`assign` for `no_device`, `automatic` for `placement_full` and `placement_offline` - no longer
given, kept for tasks stored with them; absent otherwise): the step of the countdown panel (06-web.md §4.4).
`wait_until` (time or null) only on the records `working/github_wait` (HOT-52: an operation of a live session waits for the GitHub account's quota and is checked again at that time, when it goes on by itself or is held again, ADR-1051 addendum of 2026-12-21), `blocked/quota_wait` (until 2026-12-01 `working/quota_wait`) and
`needs_decision/quota_choice` (a session suspended with `model_quota_exhausted`: the time the task continues by
itself, ADR-081 §5); categories and reasons: `contracts/enums/attention.json`; derivation: ADR-076 §2
(normative).
The record `blocked/urgency_hold` (ADR-1148 §7) carries no `wait_until`: its main session is held by the urgency rule while its organization's free subscription figure is below the threshold of the task's urgency, and it continues by itself; its `agent_state` and `situation` are `paused`, its `next_action` is `urgency` (raise the task's urgency).
While the organization's credit is used up such a task is `needs_decision/credit_empty` instead (credit first, ADR-081 §4 point 6).
Both have the main session as their ref and come before the quota wait (`blocked/quota_wait`, `needs_decision/quota_choice`): a live main session with an open hold gives one of them, whatever its `wait_until` and its reason `model_quota_exhausted` say (rule 2a a of `agent_hub.attention.derive`); the hold is read only while the switch `urgency_quota_pause` is on.
An open question of the task (rule 3a, `needs_decision/question` / `needs_decision/approval`) is shown above `blocked/urgency_hold` as above a quota wait, while `needs_decision/credit_empty` of a held task stays above the question (`BEFORE_ANSWER` of `agent_hub.attention.derive`).
A quota wait keeps `blocked/quota_wait` also while the organization's credit is used up (ADR-1148 §10 point 1).
Every change is sent to the org's browsers as the stream frame `attention` (the `attention_row`) for
users who read the task's workgroup; a refresh that changes nothing sends nothing.
Only `needs_decision` and `blocked`
records carry a ref (`operation` or `session`; none for `needs_decision/merge`, an idle task whose own pull request
- a `pr_link` with a session and no `outcome` - waits for the merge, HOT-53; `user` for `needs_decision/assigned`, a `todo` task without an agent
  captured for another person than its owner, which waits for that person: its `task.attention` goes to that person,
  and `mine` / `needs_decision_mine` count it for that person instead of the owner, ADR-351).
  A task without a record (older than the migration) gets one from the
  job `attention.backfill` within a minute (a backfilled record sends no frame and no notification); until then it
  appears in no group.
  Query values outside their form are `400 request_invalid` with the parameter's pointer.

#### 4.6.1 First-task flow (normative sequence)

1. Browser: `GET /v1/workgroups/{wg}`.
   If `devices` is empty: `GET …/device-candidates`; pick the first
   candidate; verify its certification in the platform log; append `device_assign` + wraps of `WK`, `OK` and the
   own `CK` for the device in one `POST /v1/orgs/{org}/log` batch (admins only – in a private org the single member is the admin – and only if the org has platform access, ADR-026).
   If no candidate exists or the user is no admin, the task is created anyway and waits (`no_device` / `platform_access_required`, §4.6.2) with the follow-up in the task view.
2. Browser: `POST /v1/tasks` with `task.meta` (title derived per `06-web.md` §4.2) and `prompt` events.
3. Hub (one transaction): checks, stores events, creates `task(scheduling)` and `session(requested)`, runs the
   scheduler, sets `session.device_id`, `estimate_ms`, task `starting`, writes audit; after commit: NOTIFY,
   WebSocket hint `session.start` to the device, SSE frames to browsers.
4. Runner: reconciles (`GET /v1/device/state`), starts the session (`05-runner.md` §6), pushes transitions.
5. Acceptance metric: `first_working_at − task.created_at` (both hub clock; `first_working_at` = hub receive
   time of the `working` transition) **< 10 s** (`07-testing.md` §5.3).

#### 4.6.2 Scheduler (deterministic)

Candidates = devices assigned to the workgroup, `active`, online; never a device a central certificate names (ADR-538 §1, step P1, §4.16a: a central executor runs no session VM).
**A device a platform operator closed for new
sessions** (`device.placement_paused_at`, `PUT /v1/platform/devices/{device}/pause`, §4.11; ADR-075 addendum 11)
counts as offline: the hub reads the switch from the database on every placement (a new main session, the
next session after a stop, the next attempt after a refusal, re-scheduling, the move after a device failure of §4.6.5),
so a task whose chosen device is closed goes to another device and a workgroup whose every device is closed waits
`device_offline`, exactly as with offline devices.
**A chosen device is a preference** (rule E-78 point 6, ADR-075 §6
as changed): it is taken while it is eligible among all candidates (strain counts against it while another device is not strained), otherwise the decision is made among all
candidates as without a choice.
A stored choice counts only while the actor of the task's newest `task.placement` audit row holds the role `operator` (a `POST /v1/tasks` with a device writes that row as well), so a device a member stored before rule E-78 counts as no choice (`placement_offline` and `placement_full` are no longer given; kept as known reasons of stored tasks).
Running sessions, their prompts and resumes, their subagents and their work VMs are not touched.
A closed parent device has no room for a new subagent (ADR-631 §7, §8.3 `child_elsewhere`; no gate since ADR-1284): it starts on another device with room, and only with none on its parent's device, also a closed one.
That fallback to the parent's device is today's state, an open deviation of E-78 (sharpened 2026-12-22) that ML-17 of ADR-2020 ends, never a rule.

**The load score and the order** (rule E-71, ADR-819; `agent_hub.scheduler.core`).
Every device measures the CPU use
and the RAM use of the whole device and reports both in the heartbeat it sends every 15 seconds (`cpu_use_pct`,
`memory_use_pct`, whole percentages from 0 to 100, both or neither; `05-runner.md` §3.4).
The device measures with
that regular heartbeat only: a heartbeat it sends early for a VM change, and every frame after the first of a split
heartbeat, carries no measurement; such a heartbeat is valid, stores nothing and leaves the stored score and its time
as they are.
The hub computes one **load
score** per device, `min(100, max(cpu_use_pct, memory_use_pct))` (`core.score`), stamps the measurement with its own
clock at the receipt of the heartbeat, stores every measurement (`hub.device_load`, append-only, one row per heartbeat
that carries one, so one per device and 15 seconds; the two figures are never part of the stored `device.capacity`) and keeps the newest score on the device (`device.load_score`, `device.load_measured_at`;
`agent_hub.stream.presence.record_load`, `02-data-model.md` §2.1 and §2.8).
In the same transaction it computes and stores the device's **free capacity** of that measurement (ADR-2020
D-2020-15, `core.free_share`): the smallest of the free shares of CPU, memory and disk, each clamped to 0..1 in
thousandths, the disk share being the container's room for a new session VM (measured free space less the growth of
every disk less the hub's reservations on the device) over the container's size `disk_container_size_mib`; null without
those figures.
The device lists serve it in `load` (below, with the capacity fields of every device row).
While the feature `placement_free_figure` is on (package ML-22), every placement reads the stored figure of each candidate (`device.free_milli`, `agent_hub.scheduler.load._with_free`).
Among devices of equal occupancy the **higher free figure** then comes first in the place of the lower score, while every eligible device of the decision has one: a device without one keeps the score's order for the whole decision, nothing is guessed (`core.free_ordered`).
The placement log names the figures (`free=`).
For a new session the room test of a device with a figure also asks for the work VM of 1 core (KONZEPT E-84 point 2) that it and every session placed there without its session VM yet lets expect: their disk beside the session VMs' and their RAM within the free RAM less the queue (`core.Candidate.expected_work_vms`); the targets of a move or a child keep their own room test.
A new session goes to the **eligible device with the smallest occupancy once it takes the work** - its active and reserved work units across every organization (occupying sessions, children included, running central builds, handed runs; `agent_hub.scheduler.occupancy.counts`) plus one, per its CPU cores when every eligible device reports them, else per device;
**among equal occupancies the lowest stored score; among equal scores the devices take turns** (`occupancy.turn`: the rank of the device ID moved back by the decision's round, the next value of the sequence `hub.placement_turn`).
That is the whole order (ADR-1452 amending ADR-819 §4; `core.judge`, `core.order`, `core.choose`): no level, no CPU bound, no free RAM or free slots as a rank, no inbox catch-up.
A workgroup's running VM on one device is no reason to prefer that device.
Each decision reads the occupancy after the global audit lock in its own transaction (`load.refreshed`), so the sessions placed between two measurements count one after another and spread over the eligible devices; the stored score stays as measured (ADR-1452 §3, replacing ADR-819 §7).
The job `capacity.rebalance` also moves idle main sessions where that makes the occupancy clearly more even (ADR-1452 §6, `agent_hub.capacity.balance`).

**Eligible** is a yes or a no before the order, never a rank; a device that fails one point is no candidate, whatever
its score (`core.judge`, the first failed point in this order): (1) **online** and not closed for new sessions
(above); (2) **keys** - it holds the wraps it needs; (2a) **a subscription it opens** (task 01a29cae,
`agent_hub.scheduler.reach`, `load.with_reach`): for a session whose access preference may reach a subscription
(`auto` or `subscription`, also as the access kind of a pinned combination of the Claude family), a device that opens
none of the subscriptions the session may run on - the organization's released ones and the owner's own, for `auto`
also the owner's own API key - is no candidate while another candidate that is online, holds the keys, meets the
minimum runner version, is paid and runs the task's model opens one (the session then waits for room there rather than
fail on a device that opens none); a device opens a record when it holds its owner's key by the rule of the access
decision (`eligibility.eligible_owners`) and its runner has not refused it since the device's current connection and
since the record's current version - in an order for a reason of the device (`runner_refused` with the reason
`missing`, `unreadable` or `record_invalid`, not one any device would give such as `token_expired`, `sealed_use` or
`model_not_served`: for a released record with that version as `identity`, for an own record stored after the record's
`updated_at`; no time ends it) or when the runner fetched the
record in the last 15 minutes (`runner.inbound_rejected` with the source `credential` and the target of the record:
its ID, or `<owner>:<kind>` for the owner's own subscription or API key; e.g. `wrap_unauthorized`); a platform device
that reports token files counts as one that opens one; when no candidate opens one, all stay as they are.
A new main session and the rescheduling of a waiting one (`load.decide`, `scheduler.reschedule`) ask only the device
the choice without this point falls on (`load.choose_reaching`): only when it opens none are all candidates judged and
the choice made again, so a device that opens none can stand among the eligible devices of a decision that chose
another one, and it then counts in the turn among equal devices; the moves and the failover (`load.elsewhere`) judge
every candidate (`load.with_reach`); (3) **paid** - not a platform device of an organization whose
credit is used up; (4) **a fresh score** - its stored score was measured at most 30 seconds, two heartbeat intervals,
before the hub's clock (`LOAD_FRESH_SECONDS`); the hub never falls back to an older score, another figure or a
default, so a device that never reported a measurement, a device of a runner release before E-71 and a device whose
measurement fails take no new session; (5) **room for the session** (`Candidate.fit`, below): a VM of the workgroup
on the device with room, or a new VM is possible; (6) **not refused since its last report** (below); (7) for a new session only
(`core.choose`; ADR-819 §5 point 8, ADR-910) **room for the session's work while another device has it**: a
*strained* device (`Capacity.strain`: `queue` - VMs wait in its queue, `vms_queued` above 0 or the warning's reason
`queued`; `slots` - no free VM slot after its pending sessions' new VMs and no ready pool VM, or an older runner's
reason `slots`; `memory` - the reasons `memory` or `promised`) is no candidate while a device that passed points (1)-(6)
is not strained; when every such device is strained, all stay eligible; (8) **its starts do not keep failing while
another device's do not** (rule E-78 point 6, `agent_hub.scheduler.health`): a device with at least three start
failures in the last 30 minutes - main or child sessions that ended `failed` with `vm_start_failed`, `sandbox_failed`,
`agent_start_failed`, `guest_unreachable`, `vm_set_aside`, `delivery_failed` (the runner reports it only while the
session is in its start chain) or `stalled` (the hub's watchdog ended a start that hung on
the online device, §4.6.5) before they ever worked, and sessions with a
`workvm.request` operation on the device that failed `upstream_error` (the runner's answer when the clone, boot or
resume of the work VM failed, and its operation pipeline's answer to everything else that went wrong unexpectedly in
the request: an executor exception that is no `OperationFailed` (for example `workvm_gone` when the scope's VM was
found starting or being deleted) and an `OperationFailed` code outside the closed list of
`contracts/enums/operation-error-codes.json`, which the pipeline replaces by `upstream_error` (for example
`unavailable` when the declaration of a `command` could not be read from the session's workspace) - all count: the
device did not give the session its work VM; `workvm_unavailable` does not count - the answer when it started nothing because work
VMs are not switched on, not ready or their volume is away, and to a resume whose start failed while that volume was
away or its instance could not be confirmed gone, which keeps the VM stopped with its disk; the runner's own alert
`agent-runner-vm-start-failed` fires on that one), and sessions that ended `failed` with `model_access_unavailable`
or `combination_unavailable` before they ever worked whose newest access decision on that device named no access,
held no eligible subscription and excluded one as `runner_refused` by a refusal of the device's runner that held then,
for a reason of the device - `missing`, `unreadable` or `record_invalid` (a start without a model access
because of the device, task 01a29cae; `not_eligible` does not count, it also names a record the hub's verdict does not
verify); each session counts once, so a session that asks
again after failed work VM starts counts once - is no candidate while a device that passed the points before has fewer
than three; when every such device has that many, all stay eligible.
Nothing is stored for it:
the count of the candidates is read from the session and operation rows (partial indexes, migration
`20261211210149_device_start_failures`), so a repaired device takes work again once its failures leave the window, and
the hub's textfile reports it per device (`agent_hub_device_start_failures`, alert `agent-hub-device-start-failing`,
`08-monitoring.md`).
**The platform's next attempt after a failed start goes to another device**: the attempt of
ADR-371 (`session.recovery_of`, main sessions only) whose failed session had one of those causes before it ever worked
(a start without a model access because of the device gets that attempt also when its owner holds no model
credential, `agent_hub.sessions.recovery`) avoids that session's device - it is left out of the devices points (1)-(8) found eligible over all candidates while
another of them remains, so avoiding never makes a strained or failing device eligible - and takes it again only when
none remains (`core.choose(avoid=...)`; the log line ends with `avoided=<device>`).
A work VM whose start failed is
requested again on the session's own device, a child session whose start failed gets no attempt elsewhere, a session
that already worked and whose resume failed is not counted, and an operator's chosen device that the failed start was on is avoided like any other (`core.choose(preferred=...,
avoid=...)`, the log names `preferred=<device>:avoided`).
A session that already worked and whose resume failed is not avoided either, except one whose resume the hub's watchdog ended (`stalled` with `resuming` before it, §4.6.6, task 01a29cae of 2026-12-22): its attempt avoids the device like a failed start, without being counted (`health.STALLED_RESUME`).
The targets of ADR-631 (a move, a child) are judged without point (7): their own room test decides.
The fit also
gives the countdown estimate and nothing else: a running VM of the workgroup with room 2500 ms, a stopped one
6500 ms, a new VM with `pool_ready > 0` 3000 ms else 8000 ms.

Every placement writes the hub's log line `scheduler.placed session= device= score= new_vm=yes|no pinned=yes|no
candidates=<device>:<score>,… not_eligible=<device>:<reason>,…` (INFO on the logger `agent_hub.scheduler`, which the
hub's log configuration writes to stderr): `candidates` names every eligible device with the score the decision used,
in the order of the decision (the first one is the chosen device); `not_eligible` every other device of the workgroup
with the first point it failed on - `offline`, `keys`, `subscriptions` (point 2a; for a new main session and a
rescheduled one only when the first choice opened none, so the choice was made again), `unpaid`, `none` (it never
reported a score), `stale(<seconds>)`, `full`, `refused`, `strained(<strains joined by +>)`, `failing(<start
failures>)` - or `-`.
In the same transaction the hub decides the model access of the session it places, and of every child session it
creates (ADR-818 §1, §8; `agent_hub.models.access`): the access order in `hub.session_access`, the decision with every
candidate in `hub.access_decision` and, on the same logger, the log line `access.chosen session= device= trigger=
seq= kind= source= key= wait= reason= applied= candidates=<key>=<rank>|unmeasured|<reason>,…`.
Until a runner obeys
the order (ADR-818 §14, step 3) it is recorded as not applied and changes no session.
The hub decides again for a live session (ADR-818 §6, step 4; `agent_hub.models.occasions`) when its runner reports
an observation, a reading or a refusal, when its owner's access settings, its task's consent or model, a credential
record or the release of a further subscription change, and from the job `models.access_review` every 60 s (a
release time passed; a release ended without a write; a limit of the session's access that is not older than its
order, so a decision that failed after the push of an observation or a refusal is made within that time).
A
running session keeps the access it runs on while it may use it.
With a new order for a runner that obeys, the hub writes the session's wait (`session.wait_until`,
`dfx_choice`, `wait_at`), the audit `session.model_switched` (actor `hub`) with the notification `model.switched`,
and `cause.former {access, why, until}` of the order: what the session ran on, why it leaves it (`exhausted`,
`removed`, `unusable`, `released`, `model`) and until when it is used up.
A task whose model is chosen (`task.model_id`, ADR-641 §2 as amended 2026-12-12) is placed - new, as a follow-up, a
resume, a move off a failed or full device, a child elsewhere - only on a device that announced the feature
`task.model`; a device that did not is not eligible (`outdated` in the placement log; a chosen device that did not is
left like any other that is not eligible), and while no device of the workgroup runs the model the task waits
`device_outdated` (no waiting action).
A subagent of a parent whose device has not announced `task.model` is refused
until the device is updated or the model cleared: the `subagent.request` is
`denied` with `model_not_allowed` and no child is created, neither on the parent's device nor on another one (such a
runner predates the remote children of ADR-631 §7).
No candidate: task stays `scheduling` with reason `device_offline`, `load_unknown` (devices are online, hold the keys
and are paid, but none of them has a fresh score; the hub also logs `scheduler.waiting session= reason=load_unknown
not_eligible=…` once per change of the reason) or `capacity_exhausted`; the hub re-runs the
scheduler when a device of the workgroup connects, reports capacity or is opened again by a platform operator, and
the browser shows the real reason.
**Room, and several VMs per workgroup (ADR-075 §3):** candidates include devices assigned through the organization
(`device_assign_org`).
A device has room for the session while a running VM of the workgroup has room, or a stopped
one, or a VM of it in another state, or a new VM is possible: a ready pool VM (`pool_ready > 0`) or
`vm_slots_free > 0`; else it is not eligible (`full`).
No fixed number bounds the sessions of a VM or the VMs of a workgroup
(ADR-075 addendum 2): a current runner reports no `sessions_per_vm`, so every running VM has room for the hub and
the runner measures it itself (`05-runner.md` §3.3); only for an older runner that still reports `sessions_per_vm`
the room is that number minus its occupying sessions (states `requested` … `stopping` without `suspended`, after the
workgroup's sessions placed there without a VM yet).
The former `AGENT_HUB_VMS_PER_WG` is ignored.
Each placement of
a re-scheduling round is booked on its device (a pending session and, when it needs a new VM, a slot): that is room,
not order - no start in flight is counted for the order (ADR-819 §7).
A task with a chosen
device (`placement`, a platform operator's preference, rule E-78 point 6) takes that device while it is eligible
among all candidates (with a VM, only that VM's room counts there) - its score is logged and decides nothing; strain
counts against it while another device is not strained, so a task placed by hand does not come back to a device the
moves of §4.6.3 take it off; otherwise the decision is made among all candidates as without a choice, the chosen device judged
without its VM, and the log names it (`preferred=<device>:<reason>`).
When the device is no longer assigned the choice
is ignored (automatic).
A device whose
inbox is still catching up (`device_presence.inbox_drained`, written by the pull of §6.1) and a device whose work
starts wait in its VM start queue (VM-QUEUE, `08-monitoring.md` §4.2) are no longer passed over: their score is the
only signal (both were ranks of the order that ADR-819 ended).
Reasons
while waiting and their category for the situation view:
`capacity_exhausted`, `placement_full` (the chosen device or VM was full; no longer given since rule E-78, kept for
tasks stored with it) and `wg_vm_limit` (no longer given; kept for tasks stored with it) →
`waiting_for_capacity`; `device_offline`, `placement_offline` (the chosen device was offline; no longer given since
rule E-78, kept for tasks stored with it), `keys_pending` (the
devices with room are assigned only through the organization and lack the wrap of the workgroup's current key; target
of ADR-538 §4a, step P7: a runner device of the platform is judged by the sealed-session feature its release
announces and by a central executor holding the workgroup's current key, not by holding the workgroup key itself),
`no_device` (no active device assigned), `platform_access_required` (no device assigned, the org has no device of
its own and no platform access) and `load_unknown` (no device reports its load: the online devices with the keys have
no fresh load score, ADR-819 §6) and `device_outdated` (the task's model is chosen and no device of the workgroup
announced `task.model`: a device must be updated or the model cleared) → `waiting_for_device`; `credit_exhausted` (KOR-31: the org's credit is used up and
only platform devices could take it) → `waiting_for_credit`.
For the session of an active monitor, `keys_pending` also covers devices without a wrap of a workgroup key epoch its sealed check or newest state names, while an online device holds them all (`agent_hub.monitor.keys`, ADR-940 §5).
A new VM also needs, when the device reports
`disk_free_mib`, at least 20480 MiB free.
The device state no longer sends `vm_new_allowed` (absent = a new VM is
allowed; the runner reads an older hub's value past).
The hub re-runs the scheduler also after a placement change.
Tasks waiting
with `platform_access_required`, or with `no_device` while no device could be assigned, are listed for the operator
(`GET /v1/platform/waiting`).
**Refusal for lack of capacity** (`05-runner.md` §3.4, ADR-049): when the device fails the newest main session of an
open task with `capacity_exhausted` and prompts are pending there, the hub creates the next main session (an
*attempt*: its first transition `requested` carries the reason `capacity_exhausted`) in the same transaction, without
showing the task `failed` in between; the attempt takes over the undelivered prompts (§4.6.3) and is placed by this
scheduler.
A device that refused is not eligible for the refused workgroup (`refused`), and counts with
`vm_slots_free = 0` and no pool VM for every workgroup, **until its next heartbeat** after the refusal; then it is
judged from its report like every other device (ADR-819 §5, point 7: one rule of one interval for both, in place of
the former stay behind "until another session of the workgroup is placed there").
There is no last resort: the
attempt goes to the first eligible device in the order above (the smallest occupancy, then the lowest score), and when no device is eligible it waits
`scheduling` (`capacity_exhausted`) and is placed with the next report that makes one eligible.
Not after the user
stopped the session.
Refusals in a row for the same prompts (sessions refused before they ever worked) up to
`AGENT_HUB_CAPACITY_REFUSALS` (default 3) are placed at once; from then on the next attempt waits `scheduling`
(`capacity_exhausted`) and is not placed before `AGENT_HUB_REFUSAL_HOLD_SECONDS` (default 60, `session.not_before`)
– the task never fails for want of capacity (ADR-075 §7).
The attempt resumes from the last session that
ran, on whichever device (§4.6.3; a refused session never ran an agent).
**The hub decides alone** (ADR-819 §8, in place of the former rule "a device over its capacity"): the same order
holds on every path that places a main session (a new task, a follow-up after a stop, an attempt after a refusal,
re-scheduling, a failover).
The runner measures and reports; it ranks nothing and sends no session back because it
finds itself busy: it refuses a session the hub placed only for what is physically impossible - no RAM or disk for
the VM, the macOS VM limit, a VM that cannot be cloned or booted (`05-runner.md` §3.3) - with `capacity_exhausted`,
and the hub then applies the one-interval rule above.
The runner's former host check of new main sessions (its CPU
bound and "less than a tenth of the RAM really free"), its refusal reasons for it and the last-resort admission tied
to the hub's `resume_from` are removed.
Capacity warning: the device carries `capacity_low:true` in all device lists (UI badge) when it is short of the room
for a new VM (`contracts/changes/CAPACITY-STATE.md`): less than 10 % of the RAM above the reserve free for a new VM
once the work VMs waiting in its queue have their RAM (`(memory_free_mib - memory_queued_mib) * 10 <
vm_memory_budget_mib`; a device without that RAM is short).
The warning shows room, not load, and orders nothing
(its reasons do make a device strained for a new session, point (7) of the eligibility above, ADR-910); the
CPU is no reason of it any more (`contracts/changes/E-71.md`: the reason `cpu` ended).
Next to it every device list
carries `capacity_reasons`, what the hub found short (`scheduler.core.Capacity.reasons`; each figure short below a
tenth of the RAM above the reserve): `memory` – the RAM really free (`memory_measured_free_mib`) is short; `promised` – the RAM
is free, but the room the promise to the VMs leaves (`memory_free_mib` below the measured figure) is not; `queued` –
the work and CI VMs waiting in the device's queue leave too little once they have their RAM (beside `memory` or
`promised` as well; alone when the RAM itself is free); `slots` – see below.
Web and agent tool show these reasons;
they decide none themselves.
A runner that does not report these inputs yet is judged by its VM slots: `vm_slots_free /
vm_slots_total < 0.1` (`slots`); a runner before CAPACITY-STATE reports `memory_free_mib` already less its queue and no
`memory_measured_free_mib` (a short figure is `memory`).
Such a runner (ADR-364) derives both counters from the bytes of the real host -
`vm_slots_total` the VMs of its default size the RAM above the reserve holds, `vm_slots_free` those that fit into what
is really free now (what the RAM holds; the CPU takes no slot, ADR-819 §8) - so that warning says that the host is
really short as well, but not why; `vm_memory_used_mib` is the memory the host really uses.
The metric of the same warning (alert
rule, `08-monitoring.md`) is the runner's own.
Every device row of every device list (`GET /v1/workgroups/{wg}`, `…/device-candidates`, `GET /v1/orgs/{org}/devices`,
`GET /v1/monitoring/overview`, `GET /v1/platform/fleet`) carries the hub's figures of that rule
(`agent_hub.scheduler.core.Capacity.fields`), which the web and the agent tool show without judging the inputs again:
`capacity_reasons` (above),
`memory_use` `{used_mib, budget_mib, share, short, low_below_mib}` (the memory in use, at most the budget, its share,
whether it is short, and the free RAM under which it is - a tenth of the budget), `load` (the device's load, ADR-819
§9: null for a device that never reported a measurement, else `{score_pct, cpu_pct, memory_pct, measured_at, fresh,
free, free_binding, free_shares}` - the stored score, the CPU use and the RAM use it was computed from, the hub's time
of the measurement and whether the score is fresh at the hub's clock, so no client judges the age a second time; and
the free capacity of the same measurement (ADR-2020 D-2020-15): `free` from 0 (at the limit) to 1 (wholly free) with
three decimals, the smallest of the three `free_shares` `{cpu, memory, disk}` (each 0 to 1: `1 - cpu_pct/100`,
`1 - memory_pct/100`, and the room a new session VM may still be promised in the device's container less the hub's
reservations, relative to the container's size), and `free_binding` the resource that binds it (`cpu`, `memory` or
`disk`); `free` and `free_binding` are null, and `free_shares.disk` too, for a device that reports no disk figures or
no container size (no fallback), and all of them for a measurement from before the figure; the hub computes the figure
with every heartbeat and the request reads it stored; `agent_hub.scheduler.load.load_json`)
and `session_limit` (an older runner's `sessions_per_vm`, null without a limit).
The former `cpu_use` (the load
average against the admission's bound) is removed; a row that carries it is invalid.
The rows of `GET /v1/orgs/{org}/devices` and `GET /v1/platform/fleet` also carry `start_failures`
`{count, failing, threshold, window_seconds}` (rule E-78 point 6, task 01a29cae, `agent_hub.scheduler.health.state_json`):
the starts that failed on the device in the hub's window - also a start without a model access because of the device,
whose access decision excluded a subscription as `runner_refused` by a refusal of the device's runner for a reason of
the device (`missing`, `unreadable` or `record_invalid`, §4.6.2 point 8) - and whether they take the device out of the placement of new sessions (`failing`, from `threshold` on,
while another eligible device fails less); an older hub does not send it.

**Short and room (ADR-631 §1).**
The scheduler places a *new* session; what a task already has stayed on its device
until ADR-631.
A device is **short** while its capacity warning is on (`capacity_low`, above) and its VM start queue
(VM-QUEUE, `hub.device_vm_queue`; fresh: its sample lies within 60 s of the hub's clock, behind or ahead, judged by
the database, so a sample time out of range is no queue and never an error; `agent_hub.capacity.room.fresh_queues`)
holds a start that had waited longer than `SLOW_QUEUE_SECONDS` (60 s) when
the device sampled it, judged per entry (an unreadable entry proves no wait; `agent_hub.capacity.room.waited_long`): a
work start (kind `work`), and for a CI check also a CI start (kinds `work` and `ci`);
a device **has room for a task** when it is one of this scheduler's candidates for the task's main session (pin, keys
including the owner's credential key, credit; an organization's own devices only for its tasks; each candidate is
tested, not only the best) and eligible for it (above: a fresh load score among the points), its capacity warning is
off, and its `memory_free_mib` less its queue covers the task's work VMs at their sizes
(the newest `mem_limit_bytes` samples) plus everything **booked** there; a device without a fresh load score
never has room.
Booked is every open `release_requested` mark
whose target it is, every main session a move created there without a VM yet - each with at least the task's need
stored at the request (`session.release_need_mib`: its work VMs and its waiting starts, so the start that caused a cut
stays booked after the device withdrew it) -, every child placed there whose start
its device has not reported (no test run or CI check is handed to a device since the ADR-631, addendum of 2026-12-12).
The room is computed before
the global audit lock; under it only the bookings are read again and the mark or booking is written, so two hub
processes never count the same room twice.
With these terms the hub moves a task off a short device
(§4.6.3, §4.6.5), places a new subagent on a device with room when its parent's device has none (§8.3,
`child_elsewhere`) and hands a `test.run` or a CI check to a device with room (`13-work-vm.md` §12.2a).
That a subagent goes elsewhere only when its parent's device has no room is today's state, an open deviation of E-78 (sharpened 2026-12-22) that ML-17 of ADR-2020 ends, never a rule.
All of it always: the former hub switch `AGENT_HUB_CAPACITY_MOVE` is gone (ADR-1284, the owner's rule of 2026-12-15 that a bug fix never sits behind a switch), and a hub whose environment still sets it ignores it and names it once as retired.
The queue rule of ADR-953 (decision 4, `agent_hub.capacity.stuck`) runs first in every round: a work start in a device's
fresh VM start queue that had waited longer than 600 s (before the runner's time-out of 900 s), or longer than 60 s on a full device when another device is clearly less strained (ADR-1284), moves its task - its newest main session on
that device - to a device with room, by the same release (a cut of the turn that waits for it, or a release between
turns), unless the task moved within `MOVE_COOLDOWN` (30 minutes); every hub sends `capacity_move: {api: 1}` and `queue_move: {api: 1}`.
The audit row `task.queue_wait` records each request (`moving`)
and, once per task and outcome within 30 minutes, why the task stays (`no_room`, `moved_lately`, `held`).
A turn it
cannot cut moves right after its end (`move_after_turn` marked by its `held` row); a request
that went unanswered is not asked again for that session within 30 minutes.
Since ADR-819 "room for a task" includes that the device is eligible for it by this scheduler (a fresh load
score among the points), and among several devices with room the first in the scheduler's order (the smallest occupancy, then the lowest load score, ADR-1452) is the target; the
terms of the former order of the devices (CPU over its bound, the headroom step, the free RAM as a rank) are gone.

#### 4.6.3 Follow-up prompts

The prompt is routed to the main session.
Main session `idle` → device delivers it; `suspended` → device
resumes (`claude --resume`) then delivers (when the session's VM is gone, the runner restores it from its newest
checkpoint on another VM first); `stopping`/`stopped`/`failed`, or a closed task (reopened) → the hub creates a new
main session (depth 0, same task) on the scheduler's device, **on any device of the workgroup** - except while a move
releases the session: its mark is open, or it is `stopping` with
`device_short` and no person asked to stop it (`session.control` `stop`).
Then the prompt is
held back and the session's end creates the next one on the device with room (below), so a cut turn is repeated; after a person's stop the end creates no next session, so the prompt creates the next main
session at once.
A prompt with `running_only: true` (ADR-706, the agent tool sends it for every prompt of a `channel`,
e.g. a Telegram text) is the exception: the hub neither creates a main session nor reopens the task for it - no main
session, one `stopping`/`stopped`/`failed` or a closed task is `409 orchestrator_unavailable` `not_running` and nothing
is stored, decided under the task's locks in the transaction of the write.
A new main session the hub creates
**continues the same conversation** (ADR-072): its device state names `resume_from` = the task's previous main
session once it had ended (a session that ended before it worked with a reason meaning no agent ran is skipped -
refused for lack of capacity, ended `model_outdated` for the task's chosen model, or moved off a failed device while it
still started, `device_failed`; for a new task there is then none; the same predecessor rule decides the previous
start of `context_refused` below) and `context
{object_id,session_id,created_at,size}` = the task's newest complete context checkpoint, unless a start from that
checkpoint failed (`agent_hub.contexts.start_failures`, 05-runner.md §6.6): then the entry carries `context_refused
{object_id}` instead of `context` - when the task's previous start failed from it, or always after two such failures -
and the runner starts without a checkpoint (`restore_failed`) unless its cache holds a checkpoint of the session itself
or of its source that the hub does not hold (upload pending or refused) and that is not older than the refused one
(05-runner.md §6.6).
Newest means ordered by the
creation of the checkpoint's session at the hub, then by the object ID (UUIDv7) - never by a device clock or the time
of the commit, so a late upload of an earlier session never supersedes its successor's. When `context.session_id` is
not `resume_from`, the final checkpoint of that session has not arrived yet; the runner waits for it a bounded time
(same device: its local copy; another device: it reads the device state again) and otherwise restores the newest one
and says so (`stale`).
The runner restores the transcript into the new sandbox - no workspace: a checkpoint holds
none, the hub stores no copies of code (ADR-072 addendum 2026-12-12); only a checkpoint sealed before brings its
workspace back - and starts `claude --resume` with the **same** Claude session ID; the session is told what changed
(VM or device, checkpoint time, the repositories to check out with `github.checkout` and what git did not hold, or for
an older checkpoint the workspace restored fully, partly or not, a work VM to be requested again) - as `restore.note`,
which the guest attaches with the current session facts once to the first hook answer of the resumed conversation;
Claude Code ignores a new harness file on `--resume` (05-runner.md §8).
It reports the outcome
as the outbox audit `session.context_restored {object_id,workspace,stale,unsaved?}`; the hub stores `context_restore =
restored` on the session row, with `context_reason` `workspace_from_git`/`workspace_unsaved` for a checkpoint without
workspace - the hub stores no copies of code, the note names the branches to check out with `github.checkout` and what
git did not hold (ADR-072 addendum 2026-12-12; `workspace` `git`/`git_unsaved`, `unsaved` the number of such files) -,
and `workspace_partial`/`workspace_omitted` when the workspace of a checkpoint sealed before came back only partly or
not at all (too large).
**Only** when no checkpoint can be used does the session start a new
conversation whose harness tells it to read the chat history with `get_task_messages` - the reported emergency path:
audit `session.context_fallback {reason}` (`context_missing`, `context_invalid`, `context_unavailable`,
`version_incompatible`, `restore_failed`, `model_family_changed` - a checkpoint of a session served across provider
families, refused with `context_refused.reason` `model_family`, ADR-791; `context_overflow` - a checkpoint of a session
that failed `context_overflow`, refused with `context_refused.reason` `context_overflow`, ADR-064 section 1a),
`context_restore = fallback` with that reason, the log metric
`agent_hub_session_context_total{result,reason}` and a notice on the task (`06-web.md` §4.4).
Never silent.

Prompts a main session did not deliver before it ended `stopping`/`stopped` are carried over to the next main
session of the task and delivered first, in event order; a `failed` session keeps them ("Retry" sends the newest
prompt again), except that a session whose first transition names one of `agent_hub.sessions.prompts.RETRY_REASONS`
takes them over: the hub's attempt after a refusal for lack of capacity (§4.6.2), after the owner connected model
access (ADR-079) and after a failure the platform is responsible for (HOT-51, §4.6.6), the successor after a device failure (ADR-087 section 3), the successor of a start the hub ended `model_outdated` (first transition `requested` with `model_outdated`, ADR-641 §2 as amended) and the session the conflict watch starts
(`platform_branch`, ADR-608, `POST /v1/device/pr-watch`); the next session of a move (below) takes them over as well.
The successor of a resting session the hub moved off a device not updated in time takes them over too (first transition `requested` with `runner_not_updated`, §4.6.5).
When the device itself ends the newest main session of an open task `stopped` after it delivered a prompt and prompts
are still pending there, the hub creates the next main session at once, placed like a
follow-up's, without a new prompt; after a user's "Stop" or on a closed task they wait for the next follow-up
(KOR-11).

**A task that moves off a device short of room (ADR-631 §§3, 4, and the queue rule of ADR-953 decision 4, `agent_hub.capacity.stuck`, §4.6.2; always, no gate since ADR-1284).**
A task
whose
device is short (§4.6.2) and whose main session is `idle` or `suspended` - no subagent turn, no open operation, no
dedicated Mac, not the main orchestrator's; a device chosen by hand binds nothing (rule E-78) - while another device has room is released: the job
`capacity.rebalance` (every 15 s, in turn: never asked first, then asked longest ago, then longest unused; at most `REBALANCE_PER_ROUND` = 2 per short device and round,
not again within `MOVE_COOLDOWN` = 30 min after a move) or at once a prompt to such a task sets the mark
`release_requested` with the chosen target and lists `release {reason: "device_short", within_s: RELEASE_TIMEOUT,
cut: false, requested_at}` on the session in the device state (`RELEASE_TIMEOUT` 60 s; `requested_at` is the hub time
and identity of the request, new for every new request).
The device decides (`05-runner.md` §6.7) and answers each
`requested_at` once with the outbox item `session_release {session_id, outcome, at, requested_at}` (the request's
`requested_at` echoed, so a late answer is matched to its own request and never taken for a later one): `releasing` (it ends the session
`stopping` and `stopped` with the reason `device_short` and uploads its final checkpoint) or `busy` (the session
stays).
**Held-back prompts:** while the mark is open, and while the session is `stopping` with `device_short` and no
person asked to stop it (`session.control` `stop`), a prompt is stored and routed to the session as always, but the hub
sends no hint, lists it in no device's `pending_prompts` and creates no session for it (the branch that creates a new
main session at once for an ending one is off for this case), and every operation registration of the task's sessions
fails `503 unavailable` (§8.3).
After a person's stop the end creates no next session (below), so a prompt creates the
next main session at once and operations are accepted, as for every ending session.
**Withheld prompts (KONZEPT E-89):** a device whose runner is below the minimum version gets no new prompt either: its `pending_prompts` list nothing of a session that has started, a follow-up prompt sends it no hint, and the failover sweep continues the resting session elsewhere (§4.6.5).
On
`busy`, or without an answer within `RELEASE_TIMEOUT` plus the outbox's delivery window, the mark is cleared: the
held-back prompts go to the session as today, operations are accepted again, the task stays and no cooldown starts.
**Carry-over of a move:** every end of a released session - the device's `stopped`/`device_short`, the watchdog's
`stalled` (§4.6.6), a device failure while it is `stopping` (§4.6.5), also a `releasing` or an end that arrives after
the timeout - clears the mark and runs the same carry-over, extended: it creates the next main session whenever the
carried list is not empty - the cut turn's prompt first (§4.6.5), then every undelivered prompt in event order -, also
when the released session never delivered a prompt; it places it on the stored target after checking its room again,
else on the next device with room, else through the scheduler; its first transition carries the reason
`device_short` (that makes it no released session: only the release itself - an open mark, the answer `releasing` or
`cutting`, the device's `stopping` or `stopped` with `device_short` - does, so a failed start, a later end or a
follow-up after a normal end of the moved session is handled as any other), `triggered_by` is the author of the first carried prompt, it is created after the end and after the
last carried prompt (so `resume_from` names the released session and the restore waits for its final checkpoint), and
a placement on another device writes the audit row `task.moved {from_device, to_device, reason, cut}` (its session:
the released one) and starts the cooldown.
At most one next session per release; none on a closed task or after a
person's "Stop".
Without a carried prompt no session is created: the end writes `task.moved` with the stored target
already (when one is stored), the task shows `idle`, and its next follow-up creates the new main session as after any
end by the device (`resume_from`).
**A follow-up within `MOVE_COOLDOWN` (30 min) of the released session's end**
(`ended_at > now - MOVE_COOLDOWN`) still counts as part of the move: it is placed like the end would have placed it -
the stored target first after checking its room again, else the next device with room, else the scheduler -, its
session continues the move (`moved_from`), and it writes `task.moved` (session: the released one) with the device it
chose, unless that is the source device or the end already wrote a row for that device; so without a stored target
the follow-up's row is the first.
**A follow-up 30 minutes or more after the end** is placed by the scheduler as any
follow-up (also back on the source device) and writes no `task.moved`; the row the end wrote with the stored target
stays.

#### 4.6.4 Shared sessions: sender, triggered by, queue (KOR-46, ADR-083)

- **Sender.**
  Every prompt reaches the session with the sender line of its verified author (signature and
  `wg:write` at `lh` and, when the runner received it, in its verified head; name from the author's own `member.profile`), composed by the runner and attached by the
  guest to the accepted `UserPromptSubmit` as hook context after the text (05-runner.md §5.4, §6.2).
  Prompt text is
  never a sender.
  `via_agent`: the hub received the prompt from the author's agent (audit `event.append` with
  `agent_id`) - the hub's report, shown as a qualifier.
  A prompt whose verified body carries `channel: "telegram"`
  (ADR-706) and that the hub reports `via_agent` gets the qualifier that it came over Telegram from the person's linked
  account instead (`speaker.VIA_TELEGRAM`, which replaces "through their agent"); without `via_agent` the body's
  `channel` is ignored and the line is the plain one (a person's own signature never claims a channel).
- **Triggered by.**
  Operations (§8.3), sessions (a main session: the author of the prompt it was created for; a
  child: the triggering person of its `subagent.request`) and consumption items (`usage`, `runtime`) carry
  `triggered_by`; operation and session rows show it, `GET /v1/orgs/{org}/billing` and `GET /v1/tasks/{task}/charges`
  break consumption down per person (`people`).
  Consumption stays booked to the organization.
- **Queue.**
  `GET /v1/tasks/{task}/queue`: `waiting_for_device` when the session holding the prompt has no device
  or its device is offline (the author of a follow-up gets the notification `prompt.waiting_for_device` once, also when
  the device goes offline later; a new task's first prompt shows its reason in the countdown instead); `withdrawing` while a requested withdrawal is open.
  A prompt that is not being withdrawn and still waits 5 minutes after the hub received it (the watchdog's
  `PROMPT_SECONDS`, `agent_hub.failover.watchdog`, HOT-51) carries `undelivered {since, reason}` (`device_offline`, `session_held`,
  `session_working`, `session_paused`, `session_starting`, `not_taken`, `session_ending`), shown on the task in the
  web and by `agent task queue`.
- **Delivered.**
  The steps of a main session are its transitions into `working` and its refusals; a transition into
  `working` with the reason `platform_prompt` (the device reports it for a turn a prompt of the platform started: a
  conflict notice of the watch, a continuation) is no step, so a notice never takes the place of an instruction of a person;
  neither is one with the reason `typed_prompt` (a turn of text typed into the pane, KONZEPT E-52, the window of
  E-56, ADR-544).
  Each step, in the order the hub received them, delivers the session's next prompt only when the
  hub received that prompt before the step (1 s allowed for the clocks of the hub's processes); a step before the
  next prompt delivers nothing, so a turn counted without a prompt of a person never takes a later prompt for
  delivered.
  Steps received before this rule began (`hub.prompt_steps_by_time`) are counted as before - each takes
  the next of the prompts received before it began - so the routing recorded until then stays as it was.
  Limit: a
  stray step received after a prompt (or up to the 1 s allowance before it) but before its delivery still takes it,
  and each following step then takes the next prompt one step early, until a step finds no prompt received before
  it.
  A prompt taken this way is still delivered when the device holds it `pending`; one the device holds
  `registered` or `typed` is delivered only when the guest already holds its registration; otherwise, and when the
  device holds no row for it yet, it is recorded as delivered and never handed over, as under the counting rule.
  The
  device never adopts a delivery it still holds `pending` from
  `delivered_prompt_event_ids`, and the conflict watch never resumes a session or hands over its notice while a prompt
  of a person waits for it (05-runner.md §6.3).
- **Withdraw.**
  The session holding the prompt has no device → `withdrawn` at once (a main session that never
  delivered a prompt and has nothing left is stopped); else `withdrawing`: the hub sends `reconcile` and lists the
  event in `prompt_queue.withdrawn` of the device state of the session's device; the runner withdraws a delivery that
  has not reached the guest and reports the outbox audit `session.prompt_withdrawn`, which sets `withdrawn_at`.
  A
  prompt the guest already has is delivered (`too_late`).
  Withdrawn prompts leave the routing by event ID.

#### 4.6.5 Device failure (KOR-58, ADR-087)

The code `device_failed` names a device that failed (below).
A device whose runner stays below the minimum version (KONZEPT E-89) is the point "Device below the minimum runner version", whose sessions end with the code `runner_not_updated`.

- **Failed device.**
  Offline (no fresh heartbeat of a connection that has not ended, §6.2) since `device.offline_since` for at least
  `AGENT_HUB_DEVICE_FAILOVER_SECONDS` (default 300, at least twice `AGENT_HUB_DEVICE_ONLINE_SECONDS`; hub clock only).
- **Interrupted.**
  The job `failover.sweep` (15 s) marks the active sessions there (start chain, `working`, `resuming`,
  `stopping`): `session_row.interrupted_at` (null again once the session ended), audit
  `session.interrupted {offline_since}`; the task shows `scheduling`
  with the reason `device_failed` (category `interrupted`), attention `blocked/device_failed`.
  Back online before a
  move: the mark goes (`session.interruption_ended`).
- **Move.**
  Candidates as §4.6.2 for the task without the failed device; a session of an organization's own device
  only to that organization's other devices; a task pinned to the failed device moves as well (rule E-78 point 6).
  With a placement the hub ends
  the task's sessions there `stopped` (`device_failed`), ends their `accepted`/`executing` operations `failed`
  (`device_failed`, slot freed; `subagent.request`/`human.*` slots freed too) and creates the successor
  (`failover_of`, first transition `requested` with `device_failed`, pinned checkpoint), unless a user stopped the
  session, it was `stopping` (one `stopping` with `device_short`, released for a move, gets the next session of its
  move instead, §4.6.3), or nothing is to be continued (idle, or a turn the user interrupted, with nothing
  pending).
  It takes the undelivered prompts and, for a running turn, first the last accepted prompt again (it can no
  longer be withdrawn: `409 conflict`).
  A restarted device that reports an interrupted main session `failed`
  (`device_shutdown`, `guest_unreachable`) gets the successor on any device, itself included.
- **Retired device (ADR-1006).**
  A device a platform operator retired (`device.retired_at`, §4.11) is failed at once,
  whatever its `offline_since` and the failover seconds say (`offline_since` of `session.interrupted` is its
  `offline_since`, else the retirement time).
  Its tasks move as above; a task whose main session finds no other
  device does **not** wait: its sessions there end `stopped` (`device_failed`) with their operations `failed`
  (`device_failed`), as for a closed task, and its next instruction is placed by the scheduler like any other.
- **Device below the minimum runner version (KONZEPT E-89, ADR-1299 §3).**
  For new instructions an online device whose runner is below the minimum version counts as offline: its device state lists no `pending_prompts` of a session that has started and no open `child_prompts`, and a follow-up prompt to such a main session sends no hint and notifies its author `prompt.waiting_for_device`.
  The same job `failover.sweep` takes each task whose sessions there rest (`idle`, `suspended`) while one holds a pending prompt, an open instruction or monitor work (an undelivered wake, a due run; such a device gets no run, wake or notice in its device state); nothing is interrupted, a running turn is never ended.
  It judges only a connection whose version the live channel of this release judged (`device_presence.runner_reported`).
  It takes such a task only once the device has been below the minimum for `agent_hub.failover.outdated.GRACE` (two hours), counted from the first connection the hub judged below (`device.runner_below_since`, kept across reconnects with the same old runner, cleared once it meets the minimum).
  Within that grace a hub release or a runner rollout ends nothing: the resting session keeps its withheld instruction and takes it in place once its runner reports the minimum.
  Monitor work (an undelivered wake, a due run, a notice or open message to the owner's hosted orchestrator) does not wait for the grace: a resting session with such work moves at once, with `runner_not_updated`.
  After it the sweep ends the sessions there `stopped` with `runner_not_updated` (the device did not fail), their operations `failed` (`device_failed`), and the successor's first transition is `requested` with `runner_not_updated` (`failover_of` set, a reason of `agent_hub.sessions.prompts.RETRY_REASONS`, so it takes over the pending prompts).
  The successor's session row says `runner_not_updated: true`, and the device state lists no `failovers` entry for it: the session it continues rested and accepted no instruction.
  The successor pins the task's newest complete checkpoint like every successor, so the sweep moves such a session only once the checkpoint of its last turn is complete (a checkpoint of the session from its newest rest on), or once it has rested for `agent_hub.failover.outdated.CHECKPOINT_WAIT` (10 minutes) without one (`outdated.checkpointed`).
  A session ended `runner_not_updated` before it ever worked is skipped as the previous session like one ended `device_failed` (`agent_hub.sessions.derive.NO_AGENT_REASONS`).
  The successor goes to a device that meets the minimum, or waits with `device_outdated` until the rescheduling places it; a child there whose main session runs elsewhere ends without a successor.
- **Lost device.**
  Its later transitions for the session are refused, its registrations denied (H1), its events
  stamped after the move refused (E7); it gets `reconcile` and finds the session no longer listed.
- **A device short of room (ADR-631, and the queue rule of ADR-953 decision 4, `agent_hub.capacity.stuck`; always, no gate since ADR-1284).**
  A task also moves off a device that
  works but is short (§4.6.2) while another device has room: between its turns through the release of §4.6.3, and in
  the middle of a turn that waits for a work VM start by a **cut**.
  The cut is asked for only while the turn has had
  no effect outside the platform: no operation of any session of the task other than of class `read` (the waiting
  `workvm.request` or `browser.open` aside) was registered since the hub delivered the turn's prompt, in any state but
  `rejected` and `denied` (the hub's pre-filter); no other session of the task has a turn running; and the device
  confirms the rest by its own journal (no work VM call reached a VM, no browser action, no job, no operation not yet
  handed to the hub, the turn was started by exactly that queue prompt).
  The hub lists `release {reason:
  "device_short", within_s, cut: true, prompt_event_id, requested_at}`; the device answers `cutting` (it ends the session
  `stopping` and `stopped` with `device_short`, its waiting `workvm.request` or `browser.open` ends `failed` with
  `device_short`, an implicit start is cancelled, the turn is interrupted, the final checkpoint uploaded) or `busy`.
  The `stopping` and the `stopped` of a cut session and the answer `cutting` name `cut` and `prompt_event_id`; the hub
  takes both from there, not from its mark, so a late answer and a device failure right after the `stopping` still
  repeat the turn.
  **The repeat** is that of a failed device: the next main session (§4.6.3, carry-over of a move)
  gets `prompt_event_id` again first (`redeliver_event_id`), `failover_of` = the cut session and
  `session_row.cut: true`, and its device state entry `failovers {session_id, from_session, cancelled_runs, cut:
  true}`: the runner reopens the accepted row of the cut prompt (also on the same device) and - unlike after a failed
  device, which uploads none - waits for the final checkpoint of the cut session.
  Every place that reads
  `failover_of` reads `cut` with it (the task view: a move, not a device failure; the next attempts of §4.6.2 and
  §4.6.6 keep it).
  When the bound does not hold or the device answers `busy`, nothing is cut: the turn goes on, its
  start waits as before, the task gets the mark `move_after_turn` - after a `busy` the job asks no cut of that turn
  again, so its prompts are not held back, its operations not refused once more and the round's
  `REBALANCE_PER_ROUND` not used -, and as soon as its main session is `idle` the release of §4.6.3 is sent at once,
  without cooldown.
  A subagent's waiting turn is never cut; a child on another
  device that is listed in a state other than `idle`, `suspended` or final, or that has not ended and has an
  instruction its device has neither accepted nor refused while its operation is `accepted` or `executing` or runs a
  job (`jobs` of its `session_transition`, §6.1), keeps its task between turns and from a cut.

#### 4.6.6 Failures of the platform and stalled transitional states (HOT-51, ADR-371)

- **Automatic next attempt.**
  A main session that fails with a reason the platform is responsible for
  (`vm_start_failed`, `guest_unreachable`, `sandbox_failed`, `agent_start_failed`, `agent_exited`, `delivery_failed`,
  `device_offline`, `device_shutdown`, `hook_unavailable`, `vm_set_aside`, `stalled`, `context_overflow` (ADR-064
  section 1a: the attempt starts a new conversation, `context_refused`), `model_access_unavailable` while the owner holds a model credential,
  and - whatever the owner holds - `model_access_unavailable` or `combination_unavailable` of a start without a model access because of its device
  (its access decision on the device excluded a subscription as `runner_refused` for a reason of the device and held none eligible,
  `agent_hub.scheduler.health.device_access`, task 01a29cae; the attempt avoids that device, §4.6.2)) gets the hub's next attempt, unless a user stopped it, it was `stopping`,
  the task is closed or nothing is to be continued: first transition `requested` with
  `platform_recovery`, `session_row.recovery_of`/`recovery_cause`/`recovery_attempt`, and while the attempt waits for
  its time unplaced `session_row.recovery_not_before` (when it continues by itself), audit `session.recovered`.
  It
  takes the undelivered prompts and, for a running turn - also one the platform cut off (`idle` with `device_restart`
  or `vm_lost` right after the newest `working`) when no prompt reached the hub after the cut, ADR-371 addendum of
  2026-12-04, and likewise a turn the session left for `resuming` or `suspended` without an `idle` (its device
  resumed it again while the turn ran), ADR-371 addendum of 2026-12-11 -, first the last accepted prompt again (`failover_of`
  the failed session, as §4.6.5).
  It takes that prompt again as well for a turn that ended (`idle`) to wait for a subagent or an operation at work below it, after which the watchdog ended the session's resume, unless a credit, budget, model-quota or model-switch pause came after the turn (task 01a29cae of 2026-12-22).
  The same holds for such a turn after which the session's agent exited while it rested (`agent_exited` from `idle` or from a `suspended` after the turn, task 01a29fc0 of 2026-12-22, ADR-371 addendum).
  The attempt after a resume the watchdog ended avoids that device while another one is eligible (like a failed
  start, §4.6.2 point 8, without counting as a start failure).
  Attempt n waits 30 s, 2 min, 10 min (task `scheduling`, reason `recovering`); a
  prompt of a person ends the wait.
  After three attempts in a row since the last session a person caused or the last
  session that finished a turn and went on with the next (`working`, an `idle` that is no cut, a later `working`):
  audit `session.recovery_exhausted`,
  the task stays `failed`.
- **Watchdog.**
  The job `failover.watchdog` (30 s) ends a session of an online device that stays longer than its
  maximum in `requested` (placed: 20 min since the placement), `vm_assigning` (20 min), `vm_ready` (10 min),
  `sandbox_ready` (10 min), `agent_starting` (15 min), `prompt_delivering` (20 min), `resuming` (20 min): `failed` with
  `stalled` by the hub, `reconcile` to the device, then the automatic next attempt; `stopping` beyond 10 min ends
  `stopped` with `stalled`.
  A main session whose resume began after its turn had ended (`idle` after its newest `working`) and that the
  watchdog ends in `resuming` with nothing open - no undelivered prompt, no subagent or operation at work below it -
  only rests: the task is `idle`, not `failed`, and its next prompt or notice starts a session from the newest
  checkpoint (as a session whose agent exited after its turn, addendum of 2026-12-14 to ADR-076).
  A session suspended after its turn for a credit, budget, model-quota or model-switch pause does not rest: its device resumes it for a continuation the hub cannot see, so the task stays `failed`.
  A main session in `prompt_delivering` without a prompt of the queue to deliver waits in its terminal (ADR-544) and is never stalled (`at_terminal`).
  A `resuming` main session of an active monitor whose `resuming` carries no reason (a runner before ADR-1495 section 7) is not ended while a run of that monitor on that session was reported `ok` after the resume began and within the last 20 min and no prompt routed to the session is still undelivered, for at most 60 min after the resume began (`monitor_runs`).
  A named resume (`platform_wake`), a resume for an undelivered prompt (a fixed runner resumes for a prompt of the queue without a reason), one past 60 min, runs that stop reporting `ok` and a mode that is off are a real stall, ended as above and started again by the next attempt.
  A main session `idle` or `suspended` that holds a prompt undelivered for 5 min (prompt and
  state both that old; not a model-quota wait or a credit or budget stop) is ended the same way, and the attempt takes
  the prompt at once, without the wait.

#### 4.6.7 Workflows, statuses and resolutions (WM-02, ADR-906 §1)

Every route of this section belongs to the feature `work_management` (§4.1): while it is off in the hub's
environment the route does not exist (`404 not_found`), the two task fields below are `400 request_invalid` at their
pointer, the two event kinds are `400 kind_not_allowed`, and a task row carries none of the three new fields.
The hub
holds IDs, codes, positions and times; the names are the sealed events `workflow.profile` and `resolution.profile`
(§10).
Reading needs org:member, configuring org:admin (ADR-906, open decision D-906-2).

- Endpoint: `GET /v1/orgs/{org}/workflows`
  - Right: org:member
  - Body / response: `?archived=true` → `{workflows:[workflow_summary]}`: the live workflows, with `archived` the archived ones as well, newest first (`workflow_id` descending); at most 200, the stored bound, so the answer is whole.
    `workflow_summary {workflow_id, version, created_by, created_at, archived_at, live_statuses, live_transitions, topics}`: the three numbers are the hub's
- Endpoint: `GET /v1/orgs/{org}/workflows/{workflow}`
  - Right: org:member
  - Body / response: → `{workflow}`: the summary with `statuses:[{status_id, category, category_default, archived_at}]` and `transitions:[{transition_id, from_status_id|null, to_status_id, conditions:[code], archived_at}]`, every stored one in its order (the place in the list is the position), archived ones with `archived_at`
- Endpoint: `PUT /v1/orgs/{org}/workflows/{workflow}`
  - Right: org:admin
  - Body / response: `{expected_version, statuses:[{status_id, category, category_default?, archived?, move_to?}], transitions:[{transition_id, from_status_id?:uuid|null, to_status_id, conditions?, archived?}]}` → `{workflow}`: the whole workflow, with client-chosen UUIDv7 IDs.
    `expected_version` 0 creates it, otherwise it is the stored version (`409 version_conflict` with `detail.expected`, the stored version).
    Rules and refusals below
- Endpoint: `POST /v1/orgs/{org}/workflows/{workflow}/archive`, `…/unarchive`
  - Right: org:admin
  - Body / response: `{}` → `{workflow}`: a workflow a topic still uses is not archived (`409 conflict`, `detail.reason` `in_use`); a repetition changes nothing
- Endpoint: `GET /v1/orgs/{org}/resolutions`
  - Right: org:member
  - Body / response: `?archived=true` → `{resolutions:[{resolution_id, position, created_by, created_at, archived_at}]}` by position, then ID; at most 100, the stored bound.
    The built-in resolution has no row
- Endpoint: `PUT /v1/orgs/{org}/resolutions/{resolution}`
  - Right: org:admin
  - Body / response: `{position}` (0-9999) → `{resolution}`: a new resolution under the client-chosen UUIDv7, or the new position of a stored one
- Endpoint: `POST /v1/orgs/{org}/resolutions/{resolution}/archive`, `…/unarchive`
  - Right: org:admin
  - Body / response: `{}` → `{resolution}`: an archived resolution stays on the tasks that hold it and is offered no more
- Endpoint: `GET /v1/orgs/{org}/topics/work`
  - Right: org:member
  - Body / response: `?workflow=<id>&before=<topic_id>&limit=` (1-200, default 50) → `{topics:[topic_work], total}`: the topics that use an own workflow, newest first (`topic_id` descending), with `workflow` only those that use it; `total` is the hub's number of the topics the filter selects.
    A topic the list does not name uses the built-in default workflow
- Endpoint: `GET /v1/orgs/{org}/topics/{topic}/work`
  - Right: org:member
  - Body / response: → `{topic}`: `topic_work {topic_id, workflow_id|null, keys}`, what the hub holds about a topic (`404` for an unknown topic); `keys {started_by, started_at, adopted}|null` is the start of the topic's keys (§4.6.9, WM-03)
- Endpoint: `PUT /v1/orgs/{org}/topics/{topic}/workflow`
  - Right: org:admin
  - Body / response: `{workflow_id:uuid|null, mapping?:{<status of the old workflow>: <status of the new one>}}` → `{topic}`: the topic uses a live workflow of the organization (`400` at `/workflow_id` otherwise) or, with null, the built-in default workflow.
    A `mapping` entry leads to a live status of the same category of the new workflow (`400` at `/mapping` otherwise)
- Endpoint: `GET /v1/tasks/{task}/transitions`
  - Right: task:read
  - Body / response: → `{task_id, workflow_id|null, category, status_id|null, transitions:[{transition_id|null, to_status_id|null, category, blocked_by:[{condition, field|null}]}]}`: the moves the task may take now, from its final status (`status_id`; a task whose move waits for the job is answered in the status the move takes it to)

**The status of a task.**
`task_row.status` keeps its three codes and is the category of the task's status;
`status_id` is an own status of the workflow of the task's topic, null the default status of the category - its one
stored form, also under the built-in default workflow, in which every task without a topic and every task of a topic
without an own workflow stands.
`resolution_id` null on a completed task is the built-in resolution, on any other task
none.
`status_at` is the time of the last status change.
A trigger of `hub.task` keeps the row valid for every writer
(02-data-model.md §2.4.6).

**A status change** is part of `PUT /v1/tasks/{task}/fields`, which takes two more fields: `status_id` (a live status
of the workflow of the task's topic, `400` at `/status_id` otherwise; the category follows it, and a `status` of the
same request that names another category is `400` at `/status`; null: the default status of the category) and
`resolution_id` (a live resolution of the organization, or the one the task holds, for a task that is completed once
the request is applied, `400` at `/resolution_id` otherwise; null: the built-in one).
`status` alone means "the default
status of that category".
Under an own workflow the change needs a live transition from the task's status, or from
every status, to the target whose conditions all hold for the task as the request leaves it: otherwise `409 conflict`
with `detail.reason` `transition` (no transition leads there) or `condition` with `detail.conditions`, the codes that
fail.
Under the built-in default workflow every change is allowed, as before.
A move to another topic keeps the
category: a status that is a live status of the target topic's workflow in that category stays, any other becomes the
default status there; no transition is checked for the move.
While a change of the workflow or of the topic's workflow
holds the workflow's row the request is `503 unavailable` with `Retry-After`.
The hub's own status changes - the first
prompt of a captured task, `POST /v1/tasks/{task}/close`, a reopening, a task booked as completed - pass no transition
and no condition and leave the task in the default status of the target category (ADR-906, open decision D-906-10).

**Conditions** are codes of a closed catalog the hub judges (`contracts/common.json`, `workflow_condition`):
`assignee_required` (the task has a person) and `resolution_required` (the move names a resolution; the built-in one
does not meet it).
`blocked_by` of the transitions read names each failing condition with `field`, the field of the
fields route whose value in the same request can satisfy it, so no client judges a transition.
A transition carries
at most 8.

**A workflow written whole.**
Exactly one status per category is `category_default`, named when the workflow is
created; it is never archived.
Set once: a status's `category` and `category_default`, a transition's two ends.
A
stored status or transition the body leaves out is refused; `archived: true` archives one, `archived: false` takes
that back.
Two live transitions between the same two statuses are `409 conflict` with `detail.reason` `exists`; a
request for an archived workflow is `409 conflict` with `archived`; an ID stored under another workflow or
organization is `409 id_conflict`.
Everything else out of form is `400 request_invalid` with its pointer.

**A status that goes** (ADR-906 §1; §12, invariant 1, the container rule).
A request that archives a status may name
`move_to`, a live status of the same category; else the default status of the category takes over.
The hub stores
who takes over with the archived status, archives the live transitions from and to it in the same transaction and
moves the tasks that hold it - also the tasks the admin cannot read or write.
A topic given another workflow hands
its tasks over the same way: `mapping`, stored with the topic, names the status that takes over, a status it does not
name is taken over by the default status of its category.
**A move is bounded:** one transaction moves at most 2000
tasks.
The request moves its share; the hub job `workflows.moves` (every 5 s, at most five steps of 2000 tasks per
pass, each step its own transaction) moves the rest from what the rows store, also after a restart and whatever the
feature switch says.
Until its step a task still names the status that went - an archived status, or a status of the
topic's former workflow -, which takes no new task.
**Where a waiting task goes is fixed by the stored configuration
alone** and is where a move of every change in one go had taken it, also when further changes come before the job
(ADR-906 §1, "The invariant of a move that waits"): a status that goes takes over every stored successor and every
`mapping` value of a topic of its workflow that named it; a topic's new `mapping` is stored carried forward for every
status its tasks still hold; an archive moves only the tasks of topics that use the workflow, the others go by their
topic's `mapping`.
A status change of a waiting task and the transitions read start from that final status.
Two
changes wait for the job and are `409 conflict` with `detail.reason` `moving` meanwhile: taking back the archive of a
status whose tasks still wait, and giving a topic back a workflow some of its tasks still wait to leave.
A status that
stays archived may be sent back with its stored `move_to` (the body is the whole workflow); another `move_to` is
`400`.
Each moved task gets one audit row `task.fields` `{status_id, from_status_id, cause}` (`cause`
`status_archived` or `workflow_change`) with the admin of the change as its actor, and its `task` frame; a move tells
no watcher (unlike a status change through the fields route, which tells `task.status`: the notifications of work
management below).
The answer names no task and no number of tasks.
A task's category never changes by configuration.

**Bounds.** 50 live and 200 stored workflows and 20 live and 100 stored resolutions per organization
(`413 quota_exceeded`, `detail.quota` scope `org`); 30 live statuses and 200 live transitions per workflow
(`413 quota_exceeded`, scope `workflow`, with the pointer of the list); 100 stored statuses and 400 stored transitions
per workflow, the bounds of the request's lists.
The stored bounds keep the sealed `workflow.profile` below the event
size limit (§12).

**Audit:** `workflow.put`, `workflow.archive`, `workflow.unarchive`, `resolution.put`, `resolution.archive`,
`resolution.unarchive`, `topic.workflow` on the organization, target the workflow, resolution or topic.

#### 4.6.8 Agent combination of a task **(new, ADR-1027; amended by ADR-1027, owner decision 12.12.2026)**

Behind the feature switch `multi_agent` (`src/agent_hub/features.json`).
Off: no task is pinned and nothing changes - a request that names a combination of another program is `409
combination_unavailable` with `detail.reason` `feature_off`, one that names another combination field `400
request_invalid` at it; a task answer carries `combination` only for a task pinned while the switch was on, and
`GET /v1/workgroups/{wg}` carries neither `agent_default` nor `agent_combinations`.
The detail of `409
combination_unavailable` of every route has the one key `reason` (`feature_off`, `owner_decision_open`,
`terminal_window`); a session
names its own in `combination_detail` (below).

- **Values.**
  `agent_program`: `claude-code`, `codex-app-server`, `antigravity-cli`.
  `provider_family`: `claude`,
  `openrouter`, `openai`, `google`.
  `access_kind`: `subscription`, `api_key`, `platform`.
  The allowed triples are the
  single table `agent_hub.agents.combinations`: `claude-code`/`claude`/`subscription`|`api_key`,
  `claude-code`/`openrouter`/`platform`, `codex-app-server`/`openai`/`subscription`|`api_key`,
  `antigravity-cli`/`google`/`subscription`|`api_key`.
- **`POST /v1/tasks`** takes the optional `agent_program`, `provider_family`, `access_kind` - all three or none - and
  `model_id`.
  Absent: the workgroup's `agent_default` is copied into the task at creation; the migrated default
  (`provider_family` and `access_kind` null) is `claude-code` with **the creator's current access**, resolved at the
  creation with the rules of ADR-818 §2 (the creator's preference; for `auto` the own subscription, the own API key,
  the organization's subscriptions, DFX access - `claude-code`/`openrouter`/`platform` -, in this order) and stored
  with the task.
  A triple outside the table, a partial triple (each missing field among the pointers) or a model
  outside the combination: `400 request_invalid`.
  A combination whose use waits for the owner (`subscription` of
  `google`, ADR-1027 §12 b and c; the owner decision of 2026-12-14 lifted it for `openai`): `409
  combination_unavailable` with `detail.reason` `owner_decision_open`.
  A captured task and an analysis run `claude-code` and `codex-app-server` (the owner's
  decision of 2026-12-14, ADR-1027): `antigravity-cli` is `400 request_invalid` at `/agent_program`, and its default
  does not apply to them.
  A window (`start`, E-56) runs only `claude-code`, the one program with a terminal: another
  known program is `409 combination_unavailable` with `detail.reason` `terminal_window`, and a default of another
  program does not apply to it.
- **Task answers** (`POST /v1/tasks`, `GET /v1/tasks/{task}`, the task rows of the lists and frames) carry
  `combination {agent_program, provider_family, access_kind, model_id}`.
- **Fixed.**
  `agent_program`, `provider_family` and `access_kind` never change: a write that would change one is
  `409 combination_fixed`.
  `PUT /v1/tasks/{task}/model` changes `model_id` only to a model of the pinned combination
  (else `409 combination_fixed` at `/model_id`; null is always allowed); it serves the task's next main session
  (ADR-791 §8).
- **Every session of the task** - main sessions, resumes, restarts, re-placements, failover successors, subagents
  (`subagent.request` naming another program, family or kind is refused `params_invalid`) - runs the task's
  combination.
  The one exception is the Review 2 subagent of ADR-1882: a `subagent.request` of a first-program task with the profile
  `review` that names the preferred Review 2 model of an accepted program runs that program with its own combination
  (`hub.session_combination`) while that model is in effect (every device the hub gives gate work takes the decision,
  ADR-1932 section 2 as amended on 2026-12-22, `policy.in_effect`); when neither the task's organization holds a
  subscription of the family nor the owner an own record of it, or another reason of ADR-1882 holds, the reviewer
  falls back to the base's model (ADR-1882, amendments of 2026-12-23).
  A task that has read production logs is no reason: it gets this reviewer like any task, and a log query of the task
  is admitted while the reviewer runs on its own access of the permitted family (ADR-775 section 3).
  The child's operations are bounded by its `review` profile exactly like those of a first-program review subagent;
  it has no scope of its own.
  No fallback: the settings `fallback_own_to_dfx`, `fallback_operator_to_platform` and `model_consent` do
  not apply to it.
  `GET /v1/device/state` names the pinned program in `sessions[].agent_program`, and the runner names
  it to the guest on every start and resume (`agent_program` of the guest's `POST /v1/sessions`, left out for
  `claude-code`); the guest runs exactly it or refuses, never another program.
- **Placement** (§4.6.2).
  A session whose program is not `claude-code` is placed only on a device that announces
  `agent.codex-app-server` respectively `agent.antigravity-cli` (only with an attested golden), at creation, retry,
  follow-up, transition, reschedule, wake, a capacity move and the failover sweep (§4.6.5; waiting with
  `scheduler.waiting ... detail=device_runtime` in the placement log).
  No test run or CI check is handed off a device (ADR-631, addendum of 2026-12-12).
  While no device announces the runtime the session **waits**: it
  stays `requested` (task scheduling reason `combination_unavailable`, category waiting for device) and is shown with
  `combination_detail` `device_runtime`; it is placed once a device announces the runtime.
- **Not run yet** (ADR-1027 §13).
  For a task pinned to the second or the third program the hub refuses, before any
  device is asked: a `subagent.request` (`rejected` `combination_unavailable`, detail `subagents`), a session with a
  rights profile (`profile`) and a re-placement that continues another session from its checkpoint (`restore`) - the
  order names no access and the runner ends the session with `combination_unavailable` and that detail, never
  `sandbox_failed`; the guest refuses such a start with the same cause.
- **The hub's decisions** (rule E-76).
  `sessions[].program` of `GET /v1/device/state`: the model the session runs
  (`model_id`, null: the program's default; `model_id_pref` follows it), the pinned family's allow-list
  (`models_allowed`, the relay form's list the guest gateway enforces) and the tool lists (`permitted_kinds`,
  `disabled_tools`, the guest start's `tools`; without them the guest refuses with `409 decision_missing`).
- **Access** (ADR-818 §2).
  For `openai` (the owner decision of 2026-12-14, ADR-1027 §3 amendment; ADR-1882 as amended on 2026-12-21) a
  session pinned to the subscription kind first takes the organization's `openai_subscription` record, held under the
  organization's credential key like its first-program subscriptions (ADR-1892): the order is `shared` with the
  record's ID, released by the one rule of the organization's first-program subscriptions (ADR-1882 as amended on
  2026-12-23, `access.released_owners`): the session's device holds that key, and its runner opens the record.
  A session of an admin's private organization, while the switch `admin_private_accesses` is on, then takes the record of each organization its owner is an active admin of in which its device acts (`access.admin_served`), the first free one, judged and released exactly as for a session of that organization (ADR-1907).
  Its fallback - and the access of the API key kind - is the owner's own record of the pinned kind,
  `openai_api_key` or `openai_subscription`, an owner record under `CK` exactly like `anthropic_api_key` and
  `claude_subscription` (§4.8, `PUT /v1/me/credentials/{kind}`), from which the order walks its own step (`own`).
  Only when neither exists is the session `combination_unavailable` with `combination_detail` `credential`; a record
  that cannot be used now (the device cannot open the own record, no such relay serves the session) is tried again later, and once the session's task has read production logs the family is
  left out before any record is read.
  The decision log row of an order on the organization's record names no source, so it counts for none of the first
  program's subscriptions of the organization (the end of an outage, the hold by urgency).
  Its subscription login is the device request `program.login`, routed like `claude.login` (§4.10), and only the
  device that measures the owner renews it without a request (`renewal: true` of `PUT
  /v1/device/credentials/{owner}/openai_subscription`, §6.1, `subscriptions.api` 7).
  `PUT /v1/me/model-credentials/{kind}` of the family's kinds is `404 not_found`; rows stored there before are
  listed, removable and count for no access.
  All of it belongs to the feature `multi_agent`: while it is off the hub answers the two kinds like an unknown kind
  (§4.8 and §6.1: reads and the owner's writes `404 not_found`, the device's write and renewal `403 forbidden`; the
  device's `404` read still clears its change notice of the kind, which a rotation of `CK` notes for a record stored
  while the switch was on) and
  `program.login` like an unknown request kind (`400 header_invalid`), elects no measuring device for an owner of
  that login alone and announces `subscriptions.api` 6.
  For `google` the only route is `relay` with the pinned access kind and the owner's credential of kind
  `google_api_key` (§4.8; sealed only to the central executor; check and renewal are device requests offered only to
  a central executor, §4.10).
  The kind `google_subscription` waits for the owner (ADR-1027 §12 b and c): `PUT
  /v1/me/model-credentials/google_subscription` and a `model.login` request are `409 combination_unavailable` with
  `detail.reason` `owner_decision_open`, as is a task pin or a workgroup default with access kind `subscription` of
  this family.
- **Failure.**
  A combination that cannot run fails the session visibly with the reason `combination_unavailable` and
  `combination_detail` `relay` (no central model relay of ADR-538 §3 serves the session), `credential` (no record of
  the pinned kind), `feature_off`, `subagents`, `profile` or `restore`; `device_runtime` is the detail of a session
  that waits for a device (above), and fails a session only when a guest refuses the start because its golden no
  longer has the program.

- Endpoint: `GET /v1/workgroups/{wg}`
  - Right: wg:read
  - Body / answer: carries in addition (switch on) `agent_default {agent_program, provider_family, access_kind, model_id, set_by, set_at}` - for the migrated default `claude-code` with the other five null: the creator's current access - and `agent_combinations` (the rows of the table, each `{agent_program, provider_family, access_kind, runtime_feature, relayed, held}`;
    `held` is `owner_decision_open` for a combination waiting for the owner, else null - the client shows it and keeps no list of its own)
- Endpoint: `PUT /v1/workgroups/{wg}/agent-default`
  - Right: wg:write + org:admin (the workgroup's admins; the vocabulary of §3 has no right of its own for them)
  - Body / answer: `{agent_program, provider_family, access_kind, model_id?}` (an explicit access kind) → `agent_default`; an invalid combination `400 request_invalid`; one waiting for the owner `409 combination_unavailable` (`owner_decision_open`); audit `workgroup.agent_default`; changes no existing task

Agent tool: `agent-platform workgroup agent-default show|set --program <p> --family <f> --access <k> [--model <m>]`.
The hub migration that adds the default writes no row (ADR-1027 §5): every workgroup without an admin-set default has
the migrated default, so no member loses the access they run on today.

#### 4.6.9 Issue types, the hierarchy and keys (WM-03, ADR-906 §2)

Every route of this section belongs to the feature `work_management` (§4.1): while it is off the route does not
exist (`404 not_found`), the four task fields below are `400 request_invalid` at their pointer, the two event kinds
`type.profile` and `topic.key` are refused like a kind the hub does not have, and a task row carries none of the new
fields.
The hub holds IDs, codes, numbers and times; the name of an own type and the key prefix of a topic are sealed
(§10).
Reading needs org:member, configuring org:admin (ADR-906, open decision D-906-2).

- Endpoint: `GET /v1/orgs/{org}/issue-types`
  - Right: org:member
  - Body / response: `?archived=true` → `{built_in:[{issue_type, level, icon}], types:[issue_type_own], icons:[code], colors:[name]}`: the five built-in types, the live own types (with `archived` the archived ones as well) newest first, at most 100, the stored bound; `icons` and `colors` are the closed lists a type takes.
    `issue_type_own {type_id, level, icon, color|null, created_by, created_at, archived_at|null}`
- Endpoint: `PUT /v1/orgs/{org}/issue-types/{type_id}`
  - Right: org:admin
  - Body / response: `{level, icon, color?}` → `{type}`: a new own type under the client-chosen UUIDv7, or the new icon and colour of a stored one; its level never changes (`400` at `/level`); a code outside the closed lists is `400` at its pointer; beyond 50 live or 100 stored types `413 quota_exceeded`, scope `org`
- Endpoint: `POST /v1/orgs/{org}/issue-types/{type_id}/archive`, `…/unarchive`
  - Right: org:admin
  - Body / response: `{}` → `{type}`: an archived type stays on its tasks and is offered no more; restoring needs room among the live types
- Endpoint: `GET /v1/orgs/{org}/topics/{topic}/types`
  - Right: org:member
  - Body / response: → `{topic: {topic_id, listed, types:[{issue_type, type_id|null, hidden}], offered, hidden}}`: the types the topic offers in their order (`listed` false: no list, the five built-in types); `offered` and `hidden` are the hub's numbers; at most 105 entries (the query's LIMIT).
    A route of its own beside `GET …/topics/{topic}/work`: the list is read and written whole by admins and grows to 105 entries, while `topic_work` is the small summary of a topic that `GET …/topics/work` pages through
- Endpoint: `PUT /v1/orgs/{org}/topics/{topic}/types`
  - Right: org:admin
  - Body / response: `{types:[{issue_type, type_id?, hidden?}]}` → the same: the full list, each built-in code or own type once (`400` at `/types/<i>`), a stored entry never left out and at least one not hidden (`400` at `/types`), a new own type only a live one (`400` at `/types/<i>/type_id`)
- Endpoint: `POST /v1/orgs/{org}/topics/{topic}/keys/start`
  - Right: org:admin
  - Body / response: `{items?:[{task_id, number}]}` (at most 2000) → `{keys: {topic_id, started_by, started_at, adopted}}`: starts the topic's keys once (`409 conflict`, `detail.reason` `started`, for a second start);
    every task of the topic, in every workgroup, gets a number - first the named ones with theirs (each a task of the topic the admin reads, each task and number once, else `400` at the item and nothing is written), then the others by creation from the highest named number on.
    A number is 1 to 999999999 (`task_key_number`; above it `400` at the item); a start whose numbers would pass 999999999 - the highest named number plus the topic's other tasks - is `409 conflict` with `detail.reason` `keys_exhausted` and writes nothing.
    It names no last number
- Endpoint: `GET /v1/orgs/{org}/topics/{topic}/keys/{number}`
  - Right: org:member
  - Body / response: → `{task_id, current}`: the task the key names, by its current key or one it had before it left the topic (`current` false), for a caller who reads the task; anything else, also a number out of form - not 1 to 999999999 in decimal digits without a leading zero, judged by its length before it is converted, whatever its length - `404 not_found`

**The task fields.**
`PUT /v1/tasks/{task}/fields` (§4.6) takes `issue_type` (`epic`, `story`, `task`, `bug`,
`subtask`, or `custom` with `type_id`, an own type of the organization; a built-in code clears `type_id`), `parent_id`
(a task of the same workgroup, `400` at `/parent_id` for another workgroup, an unknown task or the task itself) and
`color` (an epic's badge colour, `400` at `/color` on another level).
A type the task does not hold yet must be offered
by its topic (`400` at `/issue_type` or `/type_id`); a topic whose list offers only own types archived since offers
like a topic without a list (the five built-in types and the live own types), so archiving a type never leaves a
topic offering nothing.
The hierarchy has three levels: a parent is exactly one level above (epic → standard →
sub-task), a sub-task has a parent and its parent's topic, an epic has none, a task with children keeps its level -
else `409 conflict` with `detail.reason` `hierarchy`.
A parent holds at most 500 children (`413 quota_exceeded`, scope
`task`).
A task that moves to another topic takes its sub-tasks with it after the request (inventory V39): the request answers
once the task is moved and its follow recorded, and the hub's job `workitems.follow` gives the sub-tasks the task's
topic; each then gets an audit row `task.fields` with `cause` `parent_moved` under the person who moved the task - or,
when an automation rule's action moved it, under the hub with the rule's `rule_id` and `run_id` (ADR-906 section 8) -, the
topic and every other value the move changed on it - `status`, `status_id` and `resolution_id` (the workflow of the
new topic), `key_number` (its key in the new topic, null for none) and `sprint_id`; the moved task's own row names
`key_number` likewise, and a status the workflow set without the request naming it.
A move whose sub-tasks find too few key numbers in the new topic is `409 conflict` with `detail.reason`
`keys_exhausted`, as before.
While the follow runs, a request that would change a sub-task's topic - its `issue_type`, `type_id` or `parent_id` -
is `409 conflict` with `detail.reason` `follow_running`; it may be sent again once the follow ended; every other write
of a sub-task meanwhile lands and leaves its topic to the job.
A write of a sub-task that names none of `issue_type`, `type_id`, `parent_id`, `topic_id` and `color` never changes its
topic, whatever the state of its parent's follow; a sub-task a failed follow left behind gets its parent's topic by
the next move of the parent or by a write of its `topic_id`.
`GET /v1/tasks/{task}/follow` (`task:read`) answers `{task_id, follow}`: `follow` null when the task's sub-tasks never
followed a move of it, else `{state, topic_id, requested_at, finished_at, attempts, reason, subtasks, pending}` -
`running`, `done`, or `failed` with `reason` `keys_exhausted` (another task took the topic's last key numbers) or
`attempts_exhausted` (the job's step failed five times in a row), the topic the task was moved to, when, when it
ended, the failed steps in a row, and the task's sub-tasks now and those without its topic; a tree lives in one
workgroup, so every sub-task counted is one the reader reads (invariant 2).
A failed follow stays failed until the next move of the task starts a new one (`done` in the move's own request when
every sub-task has the new topic already) or a person takes it up again, and a new move while one runs replaces it.
`POST /v1/tasks/{task}/follow/retry` (`task:write`, the right of a move of the task; body `{}`) takes a `failed`
follow up again for the job: a new `generation`, `attempts` 0, no `reason` and no `finished_at`, due at once, the
person who retried as its requester; it answers as `GET /v1/tasks/{task}/follow` does, `running`, or `done` at once
when no sub-task is left without the task's topic and no frames are owed.
A follow that runs or is done is `409 conflict` with `detail.reason` `follow_not_failed`; a task whose sub-tasks never
followed it answers `404 not_found` like an unknown task or one the caller does not read.
A follow failed `keys_exhausted` may be retried and ends `failed` again after its next step until the topic has key
numbers for its sub-tasks.
Audit `task.follow_retry` (`reason`, the reason it had failed with; `state`, `running` or `done`; `from_kind`, who had
requested the follow before, `user` or `hub`, with `rule_id` and `run_id` for a rule's follow).
The job ends a follow only while it is still the follow it worked on (its `generation`), so a new move never inherits
an end meant for the follow it replaced; should a follow still say `done` while `pending` is above 0, a reader sees
those sub-tasks all the same - the task page names how many lack the task's topic and `task subtasks-follow` answers
the `outcome` `pending` - and the next move of the task moves them.
A move of a task with sub-tasks under another epic follows the same way: the epic each sub-task derives changed, and
their frames come from the job after the request (the follow runs, with `pending` 0, until they are sent).
A task that
leaves the level epic loses its colour in the same request (audited as `color: null`); `epic_id` is derived when a row
is read and stored nowhere.
**Watchers (ADR-906 §9):** a change of any of the four fields tells the task's watchers `task.changed` (the field
registry's `notifies`, no `notify_kind`), once per request; a sub-task that follows its parent to another topic, and a
sub-task whose epic changes with its story, tell their watchers nothing - no person changed them.

**The row and the per-reader object.**
While the feature is on `task_row` carries `issue_type`, `type_id`,
`parent_id`, `color`, `epic_id` (derived from the parents when the row is read) and `key {topic_id, number}|null` (its
current key; the prefix is the client's, from `topic.key`), and `task_reader` carries `children {total, todo,
inProgress, completed}`, the hub's count of the task's children.
The children are the task list with the query
`parent = <task>`; the query fields `type`, `own_type`, `parent`, `epic` and `key` and the list function
`childrenOf(task)` are entered in the query language (§4.18).
`GET /v1/orgs/{org}/topics/{topic}/work` answers `keys`
(`{started_by, started_at, adopted}|null`).
The condition `children_done` (every child completed) joins the condition
catalog of §4.6.7.

**Concurrent writes.**
Every writer takes the locks in one order (`agent_hub.workitems.store.LOCK_ORDER`): the
workgroup's advisory lock of its trees, then the organization's lock of its keys, then the base's order of
`append_events` and the rows of tasks, and the global audit lock last.
The trigger `task_tree` takes the tree lock for
every change of a parent, a level or a topic, the trigger `task_key_assign` the keys lock for every insert with a topic
and every topic change; the routes take them first: `PUT /v1/tasks/{task}/fields` - after it checked that the task
exists and that the caller may write it (`404`, `403`, without a lock, so a caller without the right takes no lock of
a foreign workgroup or organization; checked again under the task's row lock) - before the task's row - the tree
lock only for a request that names `parent_id`, `issue_type`, `type_id`, `topic_id` or `color`, the keys lock only for
one that names `topic_id` or `parent_id`; `POST /v1/tasks` with a `topic_id` the keys lock before its events and its
audit row; a start of keys the keys lock before its reads.
Every other write of a task's fields (status, urgency,
assignee, resolution, ...) takes neither and waits for no tree.
So the checks of a hierarchy request (levels, children,
the bound of children, the parent's topic) read what every earlier change committed, two such changes are judged one
after the other - no cycle, fourth level, story under a story or sub-task on another topic than its parent can come of
them - and no two writers of this release wait for each other in a circle.
Where the database still ends a transaction
for a deadlock or a serialization failure (only beside the previous hub code during a rollout or after a rollback,
which takes the triggers' locks after its audit row or its task's row), and where the trigger refuses what the route's
check missed, the fields route, the start of keys and every inserter of a task - the create of a task with or without
a topic, and the registration of a `person.request` after its one retry of a deadlock (§4.6.12) - answer `409
conflict` with `detail.reason` `hierarchy`, never a failure; the request may be sent again.
What serializes: hierarchy requests of
one workgroup among themselves; requests with `topic_id` or `parent_id`, creates with a topic and starts of keys of
one organization among themselves - in both switch states (switched off only `topic_id` of the fields route and of a
create exists of these).
**Switched off**, a sub-task (made while the feature was on) keeps its parent's
topic: `topic_id` for it is refused with that same `409` (integrity stays on, invariant 10, and no request is answered
or audited as a change the database did not store, invariant 5); every other request is taken as before the feature,
and a parent's move takes its sub-tasks along after the request, each audited with `cause` `parent_moved` (the job
`workitems.follow` runs in both switch states: it is the repair of a call of ADR-1191, section 6; its route
`GET /v1/tasks/{task}/follow` and `POST /v1/tasks/{task}/follow/retry` are the feature's, `404` while it is off).

**Keys for every writer.**
A task that enters a topic with started keys gets its next number from the trigger
`task_key_assign`, whoever writes it; one that leaves ends its key, which keeps resolving to it; a number is never
given twice.
A start and an insert or move run one wholly before the other (the organization's lock of its keys).
A
key number is 1 to 999999999 for every writer - the route, the contract `task_key_number`, the CHECKs of
`hub.task_key.number` and `hub.topic_key_counter.last`, the trigger and the agent tool hold the same value: nine
digits a person reads and types, room for any adopted number list, and within a 32-bit integer for every client.
A
topic whose numbers reached it numbers no further task: a task that would enter it - `PUT /v1/tasks/{task}/fields`
with `topic_id` or `parent_id` (also for the sub-tasks that follow), `POST /v1/tasks` with a `topic_id`, any statement
of another writer - is refused (`409 conflict`, `detail.reason` `keys_exhausted`; the trigger's constraint
`task_key_exhausted`), never numbered beyond it and never left without a key.
A key is written `<prefix>-<number>` as
the grammar of ADR-906 §6 has it: leading zeros of the number are taken (`SEC-012` names the number 12).
A topic keeps
at most ten former prefixes: a rename beyond that drops the oldest, whose keys in old texts then resolve no more.
The
agent tool resolves a key through the topic that holds its prefix now before one that held it before; two topics that
hold it alike are an error naming both (`key_ambiguous`), never a guess.

**Audit:** `issue_type.put`, `issue_type.archive`, `issue_type.unarchive`, `topic.types`, `topic.keys_start`
(`adopted`, the named tasks, and `numbered`, the others it numbered) on the organization, target the type or topic;
the reads append `read.org.issue_types`, `read.org.topic.types` and `read.org.topic.key`.
The new fields of a task, and
what a request's triggers changed on the task and its sub-tasks (`status`, `status_id`, `resolution_id`,
`key_number`), are audited in `task.fields`.

#### 4.6.10 Work logs and time estimates (WM-16b, ADR-906 §9)

Everything here belongs to the feature `work_management` (§4.6, ADR-906 §11): while it is off the three routes of the
work logs answer like an unknown path, the two fields are refused at their pointer, a task row carries no `time` and an
answer no `reader`; stored logs and estimates stay as they are, and the trigger of a log stays on.
The tables are
02-data-model.md §2.4.8, the contracts `contracts/changes/WM-16b.md`.

- **Units are presentation.**
  The hub holds seconds: a log 60–604800, an estimate 0–999999999
  (`agent_hub.worklogs.store.ESTIMATE_MAX`, the same bound in the CHECKs, the contracts and the agent tool).
  Both
  clients read and write `2w 3d 4h 30m` with a day of 8 hours and a week of 5 days.
- **Estimates.**
  `PUT /v1/tasks/{task}/fields` takes `estimate_seconds` (the original estimate) and
  `remaining_seconds`, each an integer 0–999999999 or null (anything else `400 request_invalid` at the field); the route
  writes the value as it is - setting the original estimate does not set the remaining one -, audits it in
  `task.fields` and tells the watchers `task.changed`.
- **The remaining estimate follows a log** by `adjust`: `auto` lowers it by the logged seconds, not below zero - from
  the remaining estimate, or from the original one while the task has none, and not at all while it has neither; for an
  edit (`replaces_id`) by the difference between the new and the replaced log, never above 999999999 -; `set` sets it,
  `leave` leaves it.
  A void leaves it unless it names `remaining_seconds`.
  Every change of it is in the audit row
  (`remaining_before`, `remaining_after`) and its old value in the history (`task_history_time`).
- **The time spent** is the sum of the live logs of a task; a voided or replaced log counts nowhere, its replacement
  once.
  `task_row.time {original, remaining, spent}` (every route that answers task rows, and the task frames).
  The
  hub sends the task's frame after every log, edit and void.
- **The per-reader object** gains `time_children {original, remaining, spent}` - the sums over the task's direct
  children (estimates over the children that hold one, null when none does; the time spent over their live logs) - and
  `time_total`, the task's own figures plus those, so no client adds them (ADR-906 §12 invariant 7).
  A tree lives in one
  workgroup, so the sums are the same for every reader of the task.
- **Who.**
  A person who may write the task logs their own work and corrects and voids their own logs; another
  person's work needs an admin of the organization who may write the task.
  The person of a log is an active member with
  access to the task's workgroup: a support person logs nothing (ADR-906 §12 invariant 16).
- **Concurrency.**
  Every write of the time takes the task's row lock first (step 3 of
  `agent_hub.workitems.store.LOCK_ORDER`) and the audit lock last; no lock is added.
  Logs, edits, voids and the fields
  route's write of the estimates of one task run one after the other: no log is counted twice, voided twice or replaced
  twice, and no change of the remaining estimate is lost.
  A deadlock or serialization failure the database still chooses such a write for (the previous hub code during a
  rollout) is rolled back and answered `409 conflict` with `detail.reason` `hierarchy`, never a `5xx`.
  The ID of a log is unique over every task, and the insert takes a conflict as an answer (`ON CONFLICT DO NOTHING`): an ID or a replacement that a writer outside the task's row lock committed meanwhile is answered as a repetition, `409 id_conflict` or `409 conflict` `voided`, never a `5xx`.
- **Watchers** (§4.9): a log, an edit and a void tell the task's watchers `task.changed` with the fields `worklogs`,
  and `remaining_seconds` when the remaining estimate changed; a change of an estimate through the fields route tells
  `task.changed` with the field's name.
- **The note** of a log is the sealed workgroup event `task.worklog` `{note}` (1–500 characters), header `task` the task
  and `ref` the log's ID, written by a person with write access to the workgroup (`POST /v1/events`); the newest
  verified event of a ref is the note.
  The hub never sees it.
- **The query** (ADR-906 §6, WM-10): the hub fields `original_estimate` (alias `originalestimate`),
  `remaining_estimate` (alias `remainingestimate`) - both empty without an estimate, the list is ordered by them - and
  `time_spent` (alias `timespent`; derived from the live logs, never empty, no order), each a number of seconds; the
  rows carry all three (`time.original`, `time.remaining`, `time.spent`).

#### 4.6.11 The task at a glance (TASK-GLANCE)

The route belongs to the feature `task_glance` (§4.1): while it is off it does not exist (`404 not_found`).
The answer and its rules are those of `contracts/changes/TASK-GLANCE.md`; the hub reads it from its database in one `REPEATABLE READ` transaction and calls no GitHub in the request.

- Endpoint: `GET /v1/tasks/{task}/glance`
  - Right: task:read (`404 not_found` for an unknown task and one the caller may not read)
  - Body / response: → `{glance}`: the task row, its attention record and usage totals, the state word (`working`, `waiting`, `done`, `failed`) with `state_since`, `last_step`, `waiting`, `model_id`, `subagents`, and `pulls` (at most 100, newest first) with `pulls_total`.
    Each pull request of a core repository (ADR-1137) the task is responsible for names its state, its reviews on the current head, CI, merge state, `reverted_by` and, once merged, its `stages` along its repository's release flow.

The job `glance.stages` (`agent_hub.glance.check`) checks the stages of the merged pull requests at GitHub in the background with the hub's read-only GitHub App and stores them (`hub.core_pull_stage`); it finds reverts by GitHub's revert title (`hub.core_pull_revert`).
After a change it sends the frame `task` of every task linked to the pull request.
A stage says only that the change is contained in the branch; the hub knows no deployment.
Its share of the App's budget (ADR-1137 section 3): one pass every 150 s with at most 5 pull requests, each at most 5 GraphQL queries of about 1 point, so at most about 25 points a pass and 600 points an hour (with the pull reader's 4,320 at 120 pushes an hour, 4,920 of the 5,000).
It runs only while the guard is `ok`: below 1,000 remaining points (`slow`) and while `throttled` it sends nothing and yields the budget to the pull reader, read again before every pull request.

**Audit:** the read appends `read.task.glance`.

#### 4.6.12 The rank and the boards (WM-05, ADR-906 §3)

Every route of this section belongs to the feature `work_management` (§4.1): while it is off the route does not
exist (`404 not_found`, and `POST /v1/tasks/rank` is answered like any other path under `/v1/tasks/` the hub does not
have), the task field `rank` is `400 request_invalid` at `/rank`, `order=rank` of the task list is `400` at `/order`,
the event kind `board.profile` is refused like a kind the hub does not have.
The
rank itself is the hub's for every writer whatever the switch says, and it is hub-internal in both states: no answer,
audit detail, frame or cursor names a rank.
Reading needs org:member, configuring org:admin
(ADR-906, open decision D-906-2), a move `task:write` on each moved task.

- Endpoint: `GET /v1/orgs/{org}/topics/{topic}/boards`
  - Right: org:member
  - Body / response: `?archived=true` → `{boards:[board], live, archived}`: the topic's live boards by position (with `archived` the archived ones as well; at most 50, the stored bound), and the computed default board first while the topic has no live stored board; `live` and `archived` are the hub's numbers of its live and archived stored boards
- Endpoint: `GET /v1/orgs/{org}/boards/{board}`
  - Right: org:member
  - Body / response: → `{board}`.
    `{board}` is a board's ID or `default-<topic ID>`, the computed default board of a topic without a live stored board (`404` once it has one; any other text `404` too, judged by its length first).
    `board {board_id, topic_id, computed, mode, swimlane, position, version, created_by, created_at, updated_by, updated_at, archived_at, columns:[{column_id, statuses, wip_max, archived_at}], unmapped}`: every stored column in its order; `statuses` the status keys a column shows (a default status by its category, any other status by its ID) in the order of the topic's workflow;
    `unmapped` the live statuses no live column shows.
    The computed board: mode `kanban`, no swimlane, one column per live status of the topic's workflow, named by its status key, version 0
- Endpoint: `PUT /v1/orgs/{org}/boards/{board}`
  - Right: org:admin
  - Body / response: `{expected_version, topic_id?, mode, swimlane, columns:[{column_id, statuses, wip_max?, archived?}]}` → `{board}`: the whole configuration under a client-chosen UUIDv7.
    A new column's `column_id` is a client-chosen UUIDv7 in canonical form (`400` at `/columns/<i>/column_id` otherwise).
    `expected_version` 0 creates the board (`topic_id` required, a topic of the organization, else `400` at `/topic_id`; it never changes); otherwise the stored version (`409 version_conflict`, `detail.expected`).
    Every stored column is named in its order (`400` at `/columns`); a column is archived by `archived: true`, its statuses then stand in no column, and an archived column stays archived (`400` at its `archived`).
    A status key is a live status of the topic's workflow and stands in at most one live column (`400` at `/columns/<i>/statuses/<j>`); a default status named by its ID is stored as its category.
    At most 10 live columns (`413 quota_exceeded`, scope `board`), 50 stored (the body's bound), and 10 live, 50 stored boards per topic (`413`, scope `topic`).
    An archived board is restored first (`409 conflict`, `archived`).
    `estimate_unit` (`points`, `time` or `tasks`; WM-07, §4.6.14) is the unit the board counts in; without it the stored unit stays (`tasks` for a new board), and every board answers it.
    A change from `scrum` to `kanban` is refused while the board has an active sprint (`409 conflict`, `sprint_active`) and archives its planned sprints, their tasks going to the backlog (§4.6.14); while those sprints hold more than 50 tasks together it is refused (`409 conflict`, `sprint_tasks`).
    The same body again changes nothing
- Endpoint: `POST /v1/orgs/{org}/boards/{board}/archive`, `…/unarchive`
  - Right: org:admin
  - Body / response: `{}` → `{board}`: an archived board keeps its columns and map; a topic whose last live board is archived has the computed default board again; restoring needs room among the topic's live boards (`413`, scope `topic`).
    An archive is refused while the board has an active sprint (`409 conflict`, `sprint_active`) and archives its planned sprints, their tasks going to the backlog, refused while they hold more than 50 tasks together (`sprint_tasks`); a restore restores none of them (WM-07, §4.6.14)
- Endpoint: `GET /v1/orgs/{org}/boards/{board}/view`
  - Right: org:member
  - Body / response: `?lane=&query=&tz=` → `{board, columns:[{column_id, statuses, wip_max, count, wip_count, over_limit, cards}], summary:{total, by_category}, readers, lanes?, lanes_total?}`:
    the board the hub computes over the tasks of its topic in the workgroups the caller reads - each live column by position with its first ten cards by rank (task rows), `count` (the hub's number of its cards the caller reads under the request's filters), `wip_count` (the hub's number of all tasks of the topic in the column, in every workgroup and without the request's filters:
    the same for every reader, the exception of a bound of ADR-906 §12, invariant 2 - a number, never a task) and `over_limit` (`wip_count` above `wip_max`: a mark, never a refusal, the same for every reader); `readers` the per-reader parts of every card (§4.6);
    `lanes` the first ten lanes of the board's swimlane and `lanes_total` the number of all (absent without a swimlane).
    `lane` filters to one lane: `none`, an urgency code, or an ID in its canonical form of 36 lower-case characters (`400` at `/lane` for any other value, an ID in upper case too, or a board without swimlane); `query` and `tz` are the hub part of a query (§4.18) as the task list takes them, without an order (`400` at `/query/order`)
- Endpoint: `GET /v1/orgs/{org}/boards/{board}/columns/{column}/cards`
  - Right: org:member
  - Body / response: `?lane=&query=&tz=&cursor=&limit=` (1-200, default 50) → `{tasks, readers, next_cursor, total}`: one live column's cards by rank, a page after the cursor; `total` the column's count under the same filters; a column the board does not show `404`.
    The cursor names the page's last card, never a rank, and the next page starts after the place that card holds when it is asked for; a cursor whose task is no task of the organization the caller reads is `400` at `/cursor`, like any cursor out of form
- Endpoint: `GET /v1/orgs/{org}/boards/{board}/lanes`
  - Right: org:member
  - Body / response: `?query=&tz=&cursor=&limit=` → `{lanes:[{key, count}], next_cursor, total}`: every lane of the swimlane with its number of cards, largest first, then by key, the lane `none` (the cards without a value) last; `total` the number of all lanes; a board without swimlane answers none
- Endpoint: `POST /v1/tasks/rank`
  - Right: task:write on each moved task
  - Body / response: `{task_ids (1-100, in their new order), before_task_id | after_task_id}` → `{tasks:[task_row]}`, the moved tasks in the order named (no rank): the tasks of one organization (`400` at `/task_ids` otherwise, and for a task named twice or the anchor among them) placed before or after the anchor in one transaction; a task the caller reads but may not write `403 forbidden`;
    a task or an anchor the caller cannot read `404 not_found` like an unknown one; nothing is moved then.
    Tasks already standing there in that order change nothing

**The rank.**
The rank (`hub.task.rank`) is the task's position in the one order of its organization:
base-36 digits compared byte by byte, at most 40 characters, never ending in `0`.
It is hub-internal: no answer, audit detail, frame or cursor names a rank, so neither a rank nor the distance between
two ranks reaches a client (ADR-906 §12, invariant 2); a client reads the order - a list ordered by rank - and moves by
anchor.
Every task has one from its insert
on (the trigger `task_rank_assign`): a new task's rank is a head, ten base-36 digits and `i`, the moment of its insert in microseconds since 1970 plus its organization's offset,
and where that does not pass its organization's last head one above it, the offset rising by the difference (`hub.task_counter.rank_last` and `rank_offset`, the
organization's own source, exported and restored with it); the existing tasks were ranked by their creation.
So no rank depends on another organization, and after a jump of the source ahead of the clock (a restore onto a clock behind, an explicit head written from outside; no route brings that about) the heads follow the clock again from the next create on.
A head written from outside the hub's moves - a restore, a statement with an explicit rank - raises the organization's source in the same trigger, so after a restore the next create and a move to the end are answered as before and the new task stands last.
From the last head on (the year 2085, also for a source at the type's maximum), and when a create's head is held already by a task a writer stored bypassing the trigger, `POST /v1/tasks` and the registration of a `person.request` are `409 conflict` with `detail.reason` `rank` (the request may be sent again).
Every head is a fixed boundary: a move takes its rank right after its lower neighbour and below the next head above it, and a spread shifts only moved tasks between two neighbouring heads.
A move's gap lies between the tasks the mover reads, and a person's move appends three digits of the moved task's own ID to the midpoint, so where the moved task stands among the tasks the mover reads depends on nothing the mover cannot read.
So a new task, committed or still in flight, stands after every task that stood before it when it took its value; a move "to the end" (after the last task the mover sees) stands before a create that commits later.
`PUT /v1/tasks/{task}/fields` takes the write-only `rank {before_task_id | after_task_id}`: the anchor is a task of the
organization the caller reads, not the task itself (`400` at `/rank` otherwise, invariant 2); with `status_id` or
`status` in the same request it is the drop of a card on a board, applied whole or not at all; the answer is the task
row (without a rank), and the audit row `task.fields` names the move as `rank` `moved` with its anchor
(`before_task_id` or `after_task_id`) where the anchor stands in the task's own workgroup - every reader of the row
reads it then -, else without one.
A task already in that place keeps its rank.
When the
midpoint of a gap would be longer than 40 characters the hub shifts up to 1600 neighbours above the gap upwards (where
the band up to the next head has no room, from the gap's lower end downwards) by one fixed distance until the first
with room behind it, in the same transaction, keeping their order, and the moved tasks take ranks in the widened gap
(the shortest rank of each of equal parts where the midpoints do not fit), so a move of several tasks fits whenever
the gap holds as many ranks.
Which neighbours the run takes, and whether a move needs a spread at all, depends on every task of the band, readable
or not (a readable task further up is shifted exactly when the tasks before it stand packed), so nothing a reader can
fetch depends on it: a shifted neighbour - also one the caller cannot read - gets no audit row and no frame, nothing a
client reads of it changes, and the answer names none; its overwritten rank is kept in `hub.row_history` (trigger
`task_history_rank`), which no route answers.
Every move request that changes a rank writes exactly one spread row - `task.rank` with `cause` `spread` on its
(first) moved task, `shifted` the number of neighbours shifted, 0 without a spread - as the last of its audit rows,
spread or not, and no list answers it (§4.11); so the number of the audit chain's rows a move writes, and where they
stand, depend on the moved tasks alone.
A move is refused (`409`, `rank`) when the 1600 neighbours on each side of its gap stand packed, readable or not: a
bound the hub accepts (ADR-906 §3).
A gap
without room, and a deadlock with a writer of a neighbour's row (also of a request of the fields route that names
`rank` and no field of the hierarchy or the keys), are `409 conflict` with `detail.reason` `rank`; nothing
moves.
A change of the rank tells no watcher (ADR-906 §9: the field is not `notifies`).
The task list orders by it with
`order=rank` (ascending; its cursor `next_before` names the page's last task, never a rank, and the next page starts
after the place that task holds when it is asked for; a cursor whose task is no task of the workgroup is `400` at
`/before`); the children of a task by rank
are the list with the query `parent = <task>` and `order=rank`.

**Concurrent writes.**
Only a move takes the organization's advisory lock of its ranks (`agent_hub.boards.ranks.RANK_LOCK`), place 2b of
the one lock order (`agent_hub.workitems.store.LOCK_ORDER`, after the tree lock and the keys lock, before the base's
order and the audit lock): the fields route for a request that names `rank` (after the right is checked without a
lock, before the task's row) and `POST /v1/tasks/rank` before the rows it moves.
So every gap is read as the previous move left it and no two moves take one rank.
No insert takes it: the trigger `task_rank_assign` gives a new task its head on the row of its organization's task
counter, which the insert locks already, and a move never takes a rank at or above the next head above its gap.
A create of a task and the registration of a `person.request` therefore wait for no move, in either state of the
switch, and close no circle with a writer that takes the audit lock first - the previous hub code included; creates of
one organization still follow each other from their insert to their commit on the row of its task counter, as before
this release.
Should the database still end one of them for a deadlock or a serialization failure (the registration after its one
retry), the answer is `409 conflict` with `detail.reason` `hierarchy` (§4.6.9), never a failure; `POST /v1/tasks/rank`
answers one with `rank`.
A write of other fields takes no rank lock and waits for none; the write routes of work logs (§4.6.10) take none
either.
Every write of a board, and the change of a board with a status that goes, takes the organization's lock of its
configuration first (the lock of §4.6.7), so a board is judged against the topic's workflow as the last change of
either left them.
What serializes: the moves of one organization among themselves; the configuration writes of one organization among
themselves, as before.

**A status that goes.**
When an admin archives a status (`PUT …/workflows/{workflow}`) or gives a topic another
workflow (`PUT …/topics/{topic}/workflow`), the same transaction ends every row of a board's map that names a status
that goes and maps the status that takes over its tasks to the same column where the board shows it in no column, with
an audit row `board.remap` (`cause` `status_archived` or `workflow_change`, `ended`, `added`) on each changed board under
the admin; each changed board gets its next `version`, so a `PUT` with the version before is `409 version_conflict`.
A card stands in the column of the status its task's stored configuration gives it
(`hub.board_status_key`), also while the task waits for the job `workflows.moves`.

**Audit:** `board.put` (`topic_id`, `version`, `mode`, `swimlane`, `columns`, `created`), `board.archive`,
`board.unarchive`, `board.remap` on the organization, target the board; `task.rank` (`cause` `moved` with the anchor
where it stands in the task's workgroup, or `spread` with `shifted`, one per move request, never listed) on the task; `task.fields` gains `rank` `moved`,
`before_task_id` and `after_task_id`.
No audit detail names a rank.
The reads append `read.org.topic.boards`,
`read.org.board`, `read.org.board.view`, `read.org.board.column.cards` and `read.org.board.lanes`.

**The sealed names.**
`board.profile` (org scope, an admin's, `ref` the board ID) holds `{name, columns: {<column ID>:
name}, quick_filters: [{id, name, query, pinned}]}`: names of 1-60 characters on one line, at most 50 columns and 10
quick filters of at most 2000 characters each (the largest body stays far below the event size limit, invariant 9).
The
hub never reads it; a quick filter is stored here (WM-05), edited by WM-19 and applied by WM-20.

#### 4.6.13 Start and due dates, overdue and the timeline (WM-09, ADR-906 §5 and §9)

Everything here belongs to the feature `work_management` (§4.6, ADR-906 §11): while it is off the timeline answers
like an unknown path, the two fields are refused at their pointer, the parameter `tz` is refused on `GET
/v1/tasks/{task}` like any name the route does not have, a task row carries no `start_date` or `due_date`, an answer no
`reader`, and the job `dates.due` does nothing.
Stored dates and due days stay as they are, and the CHECKs stay on.
The tables are 02-data-model.md §2.4.10, the contracts `contracts/changes/WM-09.md`.

- **Two dates.**
  `PUT /v1/tasks/{task}/fields` takes `start_date` and `due_date`, each a calendar day `YYYY-MM-DD` of the years
  1900 to 2999 or null (anything else - another form, a day the calendar does not have - `400 request_invalid` at the
  field); a start after the due date the task has once the request is applied is `400 request_invalid` at the pointers
  of the dates the request names.
  The route audits them in `task.fields`, keeps every overwritten date in the history (`task_history_dates`) and tells
  the watchers `task.changed`.
  `task_row` carries both (`start_date`, `due_date`, null without one).
- **Overdue** (ADR-906 §12 invariant 15).
  `task_reader.overdue` is true for a task in no `completed` status whose due date lies before the reader's day: the
  day of the time zone the request names in `tz` (`UTC` or a region's zone of the zone database; an unknown name `400
  request_invalid` at `/tz`), the UTC day without it.
  `tz` is a parameter of the reader mechanism (`agent_hub.tasks.reader`), not of single routes: every route that
  answers `reader` or `readers` takes it - `GET /v1/tasks/{task}`, `GET /v1/workgroups/{wg}/tasks`, the board view and
  its column pages and the timeline -, the routes of a later package through the same mechanism.
  The zone moves the reader's day: of `overdue`, of a query's values that depend on it - a duration, a function of the
  day and a calendar day compared with a time field - (so a query with one may select other rows in another zone) and
  of the timeline's default window (so its `window` and `summary.due_in_window`); without such a value in its query a
  route answers the same rows in the same order in every zone.
- **The condition** `due_date_required` of a workflow transition (§4.6.7): the task has a due date once the move is
  applied; the field `due_date` of the same request satisfies it.
- **The query** (ADR-906 §6, WM-10): the hub fields `start` (alias `startdate`) and `due` (alias `duedate`), of the kind
  `day` - a calendar day without a time zone; a value is a day, now moved by a duration or a function of the reader's
  day, each of the latter two naming the day of its instant in the request's time zone, never an instant; an end
  (`endOfDay`, `endOfWeek`), the first instant after its day or week, names the last day of that day or week, and
  `<` and `>=` compare with the first instant after it as for a time: `due <= endOfWeek()` and `due < endOfWeek()` are
  due by Sunday, `due < endOfDay()` is due today or before, `due >= endOfDay()` is due after today.
  Both are empty without a date, the list is ordered by them, and the rows carry both.
- **`GET /v1/orgs/{org}/topics/{topic}/timeline`** (`org:member`, read action `read.org.topic.timeline`):
  `?from=&to=&parent=&tz=&cursor=&limit=` → `{rows: [{task, span}], readers, links, summary {epics_open,
  due_in_window, late_links}, window {from, to}, next_cursor, total}`.
  - The rows are the epics of the topic in the workgroups the caller reads, by rank; with `parent` the children of that
    epic by rank, whatever their topic - a `parent` that is no epic of the topic the caller reads is `404 not_found`
    like an unknown one; an unknown topic is `404` as well.
  - `span {start, due, from_children}` of a row is its own bar where it has a date (a single date a bar of one day),
    else the bar from the earliest start to the latest due day of its direct children; null when neither has a date.
    A tree lives in one workgroup, so a span tells nothing of a task the caller cannot read.
  - `links` are the `blocks` links between two rows of the page, by link ID, at most 1000, each with `late` where the
    blocking span ends after the blocked one starts; a link to a task outside the page - and so every link to a task the
    caller cannot read - is neither answered nor counted.
  - `summary` counts over the epics of the topic the caller reads and their children, alike on every page:
    `epics_open` (in no `completed` status), `due_in_window` (due date in the window) and `late_links`.
  - The window (`from`, `to`, both or neither) is at most 731 days; without both it is the 91 days from the reader's
    day; a malformed or too long window is `400 request_invalid` at `/from` or `/to`.
    Rows are not filtered by it.
  - Pages of at most 100 rows (default 50; fewer than the 200 of a list, so a page with its spans, readers and summary
    stays within the bound of E-87) after the row the opaque `cursor` names (`{id}`, the rank stays the hub's);
    a cursor of no task of the organization the caller reads is `400` at `/cursor`; `total` is the number of rows of
    the whole list.
  - `readers` beside the rows: the progress of an epic's children is `readers[].children`, the overdue mark
    `readers[].overdue` for the day of `tz`.
- **The due-day job** `dates.due` (every five minutes): the open tasks whose due date is the current UTC day are
  recorded once per task and day in `task_due_day` (the record of "once" and the event of the rules of ADR-906 §8), and
  each recorded task tells its assignee `task.due` (§4.9) while that person reads the task and has not switched the
  preference `due` off; one audit row `task.due {day, notified}` per recorded task.
  A due day that passed while the job did not run is not told on a later day.
  Two runs at once and a run after a crash tell every task once per due day.

#### 4.6.14 Sprints, story points and the backlog (WM-07, ADR-906 §4)

Every route of this section belongs to the feature `work_management` (§4.1): while it is off the route does not exist
(`404 not_found`), the task fields `sprint_id` and `points` are `400 request_invalid` at their pointer, the query fields
`sprint` and `points` and the functions of the sprints are unknown, and the event kind `sprint.profile` is refused like
a kind the hub does not have.
The trigger `task_tree_sprint` keeps every stored sprint valid whatever the switch says (02-data-model.md §2.4.11).
Reading needs org:member; planning - creating, starting, completing, archiving and restoring a sprint - org:member
with write (ADR-906, open decision D-906-2: planning stays with everyone who may write the tasks), a task's sprint and
points `task:write` on the task.
Every act on a sprint, and a fields request that names `sprint_id` or `parent_id`, takes the organization's lock of
its sprints first (place 2c of `agent_hub.workitems.store.LOCK_ORDER`); a deadlock the database still chooses such a
transaction for is `409 conflict` (`hierarchy`), never a failure.

- Endpoint: `GET /v1/orgs/{org}/boards/{board}/sprints`
  - Right: org:member
  - Body / response: `?state=&archived=true&before=&limit=` → `{sprints:[sprint], next_before, total}`: the sprints of a stored board, newest number first, those of one state only with `state` (`planned`, `active`, `closed`), the archived ones only with `archived`; `before` a sprint number (1 to 2000), `limit` 1 to 200 (default 50); `total` the number of all the filters select
- Endpoint: `GET /v1/orgs/{org}/sprints/{sprint}`
  - Right: org:member
  - Body / response: → `{sprint}`: `sprint {sprint_id, board_id, number, state, start_date, end_date, started_at, started_by, completed_at, completed_by, created_at, created_by, archived_at, archived_by}`; days are UTC days `YYYY-MM-DD`
- Endpoint: `PUT /v1/orgs/{org}/sprints/{sprint}`
  - Right: org:member (write)
  - Body / response: `{board_id?, start_date?, end_date?}` → `{sprint}`: a new planned sprint under a client-chosen UUIDv7, numbered after the board's highest number; `board_id` names a stored, live board of mode `scrum` of the organization (`400` at `/board_id` for none, `409 conflict` `board_not_scrum` or `archived`).
    Or the days of a stored planned or active sprint: an active one keeps both (`400`), a closed one is `409 conflict` `closed`, an archived one `archived`, and another `board_id` is `400` at `/board_id`.
    Days: both or neither, the end not before the start, at most 366 days in all, the years 1900 to 2999 (`400` at `/start_date` or `/end_date`).
    At most 20 planned and active and 2000 sprints per board (`413 quota_exceeded`, scope `board`).
    The same body again changes nothing
- Endpoint: `POST /v1/orgs/{org}/sprints/{sprint}/start`
  - Right: org:member (write)
  - Body / response: `{start_date, end_date}` → `{sprint}`: a planned sprint becomes the board's active one with its days, also an empty one; `409 conflict` `sprint_active` while the board has one, `state` for a sprint that is not planned, `archived` for an archived one, `board_not_scrum` once the board is no live Scrum board; starting the active sprint again with its days changes nothing.
    Its assignees are told `sprint.state` (§4.9)
- Endpoint: `POST /v1/orgs/{org}/sprints/{sprint}/complete`
  - Right: org:member (write)
  - Body / response: `{to_sprint_id?}` → `{sprint, moved, to_backlog}`: the active sprint is closed and keeps no open unit - a task with its sub-tasks in the sprint, open while one of them is open, moved whole.
    The open units the caller may write go to `to_sprint_id` (a planned sprint of the same board, `400` at `/to_sprint_id` otherwise; within its capacity: units that would fill it beyond 50 tasks refuse the whole completion, `413 quota_exceeded` scope `sprint`, and nothing changes), else to the backlog; every other open unit goes to the backlog (ADR-906 §12, invariant 1's container rule).
    `moved` and `to_backlog` count the tasks the caller reads, never one the caller cannot read; each moved task gets its audit row `task.fields {sprint_id, cause: sprint_complete}` and its frame; `409 conflict` `state` for a sprint that is not active.
    The row of a task the caller cannot read has the hub as its actor and the caller in `by`, so the caller's own actions list no such task.
    Every act under the container rule (completing or archiving a sprint, archiving a board or changing it to `kanban`) fills its rows up to the capacity of a sprint with rows `sprint.pad` of no organization, each row at a random place, so the places (`seq`) of the rows a reader lists tell nothing of a task the reader cannot read (ADR-906 §12, invariant 2).
    Its assignees are told `sprint.state`
- Endpoint: `POST /v1/orgs/{org}/sprints/{sprint}/archive`, `…/unarchive`
  - Right: org:member (write)
  - Body / response: `{}` → `{sprint, to_backlog}`: a planned sprint is archived, every task in it going to the backlog (`cause: sprint_archived`, the container rule; `to_backlog` over the tasks the caller reads); an active or closed sprint is not (`409 conflict` `state`).
    A restore needs the live Scrum board and room among its planned and active sprints and holds no task; a repetition changes nothing
- Endpoint: `GET /v1/orgs/{org}/sprints/{sprint}/health`
  - Right: org:member
  - Body / response: `?tz=` → `{health}`: `sprint_health {sprint_id, state, unit, estimate:{total, todo, inProgress, completed}, tasks:{total, todo, inProgress, completed}, days:{total, elapsed, remaining}|null}`.
    The figures count the current tasks of the sprint the caller reads, the estimate in the board's unit.
    `days` counts the sprint's first and last day, `elapsed` those begun on the reader's day in `tz` (UTC without it, ADR-906 §12 invariant 15)
- Endpoint: `GET /v1/orgs/{org}/boards/{board}/backlog`
  - Right: org:member
  - Body / response: `?query=&tz=` → `{board, sprints:[{sprint, count, estimate, tasks}], backlog:{count, estimate, more, tasks}, sprints_planned, readers}`, over the tasks of the board's topic the caller reads.
    For a stored Scrum board: the sprints that take tasks (the active one first, then the planned ones by number), each with its count, its estimate in the board's unit and its first five tasks by rank, then the backlog proper - the open tasks in no sprint (no epic) with the first ten by rank.
    The backlog's `count` and `estimate` are over its first 1000 tasks by rank and `more` is true when it holds more, so the read does not grow with the topic (rule E-87).
    For another board (and the computed default board) there is no sprint, and the backlog is the tasks not yet begun (category `todo`).
    `query` and `tz` are the hub part of a query as the task list takes it, without an order (`400` at `/query/order`); `sprints_planned` the number of the board's planned sprints; `readers` the per-reader parts of every task of the answer
- Endpoint: `GET /v1/orgs/{org}/boards/{board}/backlog/tasks`
  - Right: org:member
  - Body / response: `?sprint=&query=&tz=&cursor=&limit=` → `{tasks, readers, next_cursor, total, estimate, more}`: one part of the backlog by rank - `sprint` one sprint of the board (`400` at `/sprint` for any other text), else the backlog proper.
    A page starts after the task the cursor names (the cursor names a task, never a rank; `400` at `/cursor` otherwise), `limit` 1 to 200 (default 50).
    `total` and `estimate` are the part's count and estimate under the same filters, over its first 1000 tasks by rank, and `more` is true when it holds more

The board routes of §4.6.12 take `?sprint=`: a stored board of mode `scrum` shows the tasks of one sprint - the one
`sprint` names, else its active sprint, else none and no card -, its WIP counts are over the tasks of that sprint, and
a board of another mode takes no `sprint` (`400` at `/sprint`).
The view answers `sprint` (the sprint shown, or null), every column and the summary `estimate` (the figure of the same
cards in the board's unit), and `summary.sprint` the health of the sprint shown for the reader (null without one).

`PUT /v1/tasks/{task}/fields` takes `sprint_id` (a planned or active, not archived sprint of the task's organization on
a board of the topic the task has once the request is applied, or null for the backlog; `400` at `/sprint_id`
otherwise and for an epic) and `points` (a whole number from 0 to 999, or null; `400` at `/points`).
A sub-task follows its parent: its sprint is the one its parent is in while that takes tasks, a request naming
another value for it is `400` at `/sprint_id`; a task whose sprint changes takes its sub-tasks with it (each with its
audit row `task.fields {sprint_id, cause: parent_sprint}` and frame), except a completed sub-task that stays in a
closed sprint; a sub-task that gets a parent takes its parent's sprint; a move to another topic or to the level epic
leaves the sprint.
A closed sprint holds only completed tasks: a task of one that is reopened - its status or workflow status leaves the
category `completed` through this route, a prompt reopens it, or any other writer does - leaves the sprint in the same
write for the backlog, a sub-task too, and the task's audit row
`task.fields` names the new `sprint_id` (ADR-906 §4).
A sprint holds at most 50 tasks, every task of a unit counted (`413 quota_exceeded`, scope `sprint`; the exception of
a bound of ADR-906 §12 invariant 2).
The task row carries `sprint_id` and `points`; the per-reader object `points_children` (the sum of the points of the
task's children that hold points, null when none does) and `points_total` (its own plus those).
The query fields are `sprint` (counted per value) and `points` (alias `storypoints`, the list ordered by it), the list
functions `openSprints()`, `futureSprints()` and `closedSprints()`; the condition `points_required` of a transition
holds for a task with points, which the same request may give.

`sprint.profile` (org scope, a member's, `ref` the sprint ID) holds `{name, goal?}`: a name of 1-60 characters on one
line and a goal of 1-1000 characters; the hub never reads it.

#### 4.6.15 Automation rules (WM-14, ADR-906 §8)

Every route of this section belongs to the feature `work_management` (§4.1): while it is off the route does not exist
(`404 not_found`), the event kind `rule.profile` is refused like a kind the hub does not have, and the job
`automation.rules` runs no rule and moves no cursor: its one write is the mark `paused` of its own cursor row, once.
Reading needs org:member; saving and archiving a rule org:admin with write (ADR-906, open decision D-906-2).
The routes of a task are for the members of its workgroup: a support person gets `404` on the reads and `403` on the
answer (ADR-906 §12, invariant 16).
The contracts are `contracts/changes/WM-14.md`.

- Endpoint: `GET /v1/orgs/{org}/rule-catalog`
  - Right: org:member
  - Body / response: → `{catalog}`: the triggers, the fields of `field_changed`, the actions, the fields of an action `field`, the recipients of `notify`, the values of the condition `actor`, the most actions of a rule and the three rules the order names, ready to save (`templates`)
- Endpoint: `GET /v1/orgs/{org}/rules`
  - Right: org:member
  - Body / response: `?topic=&archived=true&before=&limit=` → `{rules:[automation_rule], next_before}`: the rules of the organization, newest ID first; with `topic` those of that topic and of the whole organization, with `archived` only the archived ones; `before` a rule ID, `limit` 1 to 200 (default 50)
- Endpoint: `GET /v1/orgs/{org}/rules/{rule}`
  - Right: org:member
  - Body / response: → `{rule}`: `automation_rule {rule_id, org_id, topic_id, trigger, condition, actions, state, version, saved_by, saved_at, created_by, created_at, archived_by, archived_at}`
- Endpoint: `PUT /v1/orgs/{org}/rules/{rule}`
  - Right: org:admin (write)
  - Body / response: `{topic_id, trigger, condition, actions, enabled}` → `{rule}`: created under a client-chosen UUIDv7 or replaced whole; the caller becomes `saved_by`, whose rights the rule acts with, and `version` counts the saves.
    The catalog of ADR-906 §8 decides what a rule takes (`400 request_invalid` with the pointer of the place otherwise): no function of a reader and nothing that names a task in the condition.
    The topic is one of the organization and every person the rule names an active member (`400`); a status is judged at run time.
    At most 200 rules not archived and 2000 in all per organization (`413 quota_exceeded`, scope `object`); an archived rule is `409 conflict` `state`; an ID another organization holds is `409 id_conflict`; the same body again changes nothing
- Endpoint: `POST /v1/orgs/{org}/rules/{rule}/archive`
  - Right: org:admin (write)
  - Body / response: `{}` → `{rule}`: the rule runs no more; a repetition changes nothing
- Endpoint: `GET /v1/orgs/{org}/rules/{rule}/runs`
  - Right: org:member
  - Body / response: `?workgroup=&before=&limit=` → `{runs:[automation_run], next_before}`: the runs of the rule on the tasks of one workgroup of the organization the caller reads as a member (`workgroup` required; another one `404` like an unknown one), newest first.
    `automation_run {run_id, rule_id, rule_version, task_id, trigger, outcome, depth, at}`; `before` a run ID - a position, never a run the hub looks up -, `limit` 1 to 200 (default 50)
- Endpoint: `GET /v1/tasks/{task}/rule-runs`
  - Right: task:read
  - Body / response: `?before=&limit=` → `{runs, next_before}`: the runs of every rule on the task, newest first
- Endpoint: `GET /v1/tasks/{task}/offers`
  - Right: task:read
  - Body / response: `?before=&limit=` → `{offers:[automation_offer], next_before}`: the offers to start an agent on the task, newest first (default 20)
- Endpoint: `POST /v1/tasks/{task}/offers/{offer}/answer`
  - Right: task:write
  - Body / response: `{answer}` → `{offer}`: `taken` or `dismissed`, once (`409 conflict` `state` for an answered or lapsed offer), by the person the offer was made to (`403 forbidden` for anybody else; an offer made to nobody by whoever may write the task); the hub starts nothing

A rule's change goes through the write of `PUT /v1/tasks/{task}/fields` under the hub as the actor: its audit rows
`task.fields`, `task.close`, `task.watch` and `task.offer` name `rule_id` and `run_id`, and a close of a rule has `by`
`hub`.
Every `task.fields` row that gives a task another parent names, beside `parent_id`, the parent it left
(`from_parent_id`, null: none), whoever made the change: the job reads whose child a moved task was from that row, never
from the task's history.
The notification kinds are `task.agent_offer` and `automation.notice` (§4.9).
`rule.profile` (org scope, an admin's, `ref` the rule ID) holds `{name, description?}`: a name of 1-100 characters on
one line and a description of 1-2000 characters; the hub never reads it.

### 4.7 Operations (read-only for browsers)

`GET /v1/tasks/{task}/operations` (task:read) → newest first; `GET /v1/operations/{id}` (task:read) → operation
with transitions and the IDs of the `operation.params` / `operation.result` events.

### 4.8 Credentials

- Endpoint: `GET /v1/me/credentials`
  - Right: user
  - Request → Response: → `[{kind,version,epoch,updated_at}]`
- Endpoint: `GET /v1/me/credentials/{kind}`
  - Right: user
  - Request → Response: → record (`04-crypto.md` §4.4)
- Endpoint: `PUT /v1/me/credentials/{kind}`
  - Right: user
  - Request → Response: `{record,expected_version,account_ref?,bot_id?}` (0 = create) → `{version}`; `409 version_conflict`; `bot_id` (ADR-706) required for `telegram_bot` and refused for every other kind (`400 request_invalid`, pointer `/bot_id`, also when it is missing): the bot's numeric ID in plaintext, kept in `hub.telegram_bot_use`;
    a `bot_id` another user's claim holds (the claim of a bot the serving device confirmed, `PUT /v1/device/telegram/{owner}`) is `409 id_conflict` with `detail.reason` `bot_in_use` (a reason, not an error code of its own) and nothing is stored; a write with another `bot_id`, or a removed record's ID written again, marks the old row `removed_at` (when one is not removed yet) and inserts a new one;
    a new version with the same `bot_id` (a new token of that bot, or a device's link) sets the row's state back to `unchecked` with `state_at` and audits it as `telegram.status` (the claim stays; the serving device checks the version with `getMe` again), while a `CK` rotation (`records.rotate`) keeps the token and the state;
    deleting the record sets `removed_at` and clears `claimed` of the row - the hub never deletes the row (E-66), the credential row itself goes by the existing delete; `author` = the user or the user's own-identity agent (its key, certificate checked under the user's identity; ADR-082 §9.5);
    `account_ref` only for `claude_subscription` (else `400 params_invalid`): the account behind the sealed token, `409 subscription_duplicate_account` and nothing stored when it is already a subscription of one of the caller's organizations (HOT-39, ADR-081 §8)
- Endpoint: `DELETE /v1/me/credentials/{kind}`
  - Right: user
  - Request → Response: → `{}`; the live row is deleted, its metadata stays in `row_history` without `ct` (E-66); hint `credentials` to all eligible devices (they purge caches); for `telegram_bot` the row of `hub.telegram_bot_use` is not deleted but marked `removed_at` and unclaimed (E-66, ADR-706)
- Endpoint: `GET /v1/me/telegram` **(ADR-706)**
  - Right: user
  - Request → Response: → `{telegram: null | {bot_id, state, state_at, refused, blocked}}`: the status of the user's Telegram bot of the hosted orchestrator as the device reports it (`state` `unchecked` until a device reports and again after a new record version of the same bot written through `PUT /v1/me/credentials/telegram_bot` or the device write of a link - a `CK` rotation (`records.rotate`)
    keeps the token and the state -, then `ok`, `token_revoked`, `conflict`, `unreachable`, `mismatch`; `refused` and `blocked` counters), metadata only; `null` without a `telegram_bot` record; read audit `read.me.telegram`
- Endpoint: `POST /v1/me/telegram/test` **(ADR-1495)**
  - Right: user
  - Request → Response: `{}` → `{message_id, ordered}`: orders one message `Testnachricht: Monitor-Meldungen kommen an.` that the caller's hosted orchestrator passes on to the caller's linked chats, through the path of the monitors' dead-man alert (ADR-1495 §4).
    The message is `hub.monitor_message` channel `orchestrator`, listed with the orchestrator's notices of the kind `monitor` of `GET /v1/device/notices` (§6.1).
    The route tells the device of the caller's live orchestrator session (`notice_now`), and while that session has ended places it again as the monitor sweep does (ADR-1495 §3, audited `monitor.orchestrator`);
    at most one test message per owner is open: a repeat answers the open one with `ordered` false and writes nothing; `409 conflict` (reason `no_orchestrator`) without a hosted orchestrator; audited `monitor.message {notice_id, channel, event, outcome, delivery_id}` (actor and target the user)

For the kinds `github` and `claude_subscription` (KOR-69, ADR-090: further Claude subscriptions of a user, reached through `/v1/subscriptions/{id}` and `/v1/device/subscriptions/{id}`) the endpoints `/v1/me/credentials[/{kind}]`, `/v1/device/credentials/{owner}/{kind}` and the rotation address the owner's **primary** record only,
so clients and runners from before KOR-47 keep working with exactly the account they knew; further accounts and company accounts (owner = an organization) are reached through `/v1/github-identities/{id}` and `/v1/device/github-identities/{id}` (ADR-078).
After the primary record was deleted the old endpoints answer `404` as after a disconnect.
| `POST /v1/me/credentials/rotate` | user | `{epoch,wraps[],records[]}` → `{}` (CK rotation, all records re-encrypted atomically; non-primary `github` records may be left out and keep their epoch, a current client re-seals them, ADR-078 §1); records and wraps by the user or by the user's own-identity agent (ADR-082 §9.5) |
| `GET /v1/me/github-identities` | user | → `{identities:[{id,owner_id,owner_kind,primary,version,epoch,created_at,updated_at,app}],defaults:[{scope,scope_id,identity_id,set_by,set_at}],enablement:[{identity_id,wg_id}],choices:[{wg_id,usable,usable_others?,automatic}]}`: the caller's own `github` records and the company records of every organization the caller is an active member of;
the defaults of those organizations and of their workgroups the caller reads, without a default naming a company record in a private organization; the workgroups each of those company records is enabled for, among the workgroups the caller reads (every workgroup of an organization the caller administers);
per workgroup the caller has access to (sorted by workgroup) what a task there may choose as the hub computes it (rule E-58): `usable` – the own records, then the company records of the workgroup's organization enabled for it (none in a private organization), in list order: what a task the caller owns may choose –, `usable_others` – those company records alone:
what a task of another owner may choose (ADR-628) – and `automatic` – the workgroup's default, else the organization's, each only while enabled for the workgroup; null in a private organization or without one (the task owner's own account acts where the owner released it to the workgroup, ADR-628, ADR-636);
`PUT /v1/tasks/{task}/github-identity` refuses the caller's own records for a task of another owner.
Clients show these and compute neither; they keep only their checks of what they verified themselves (an own record that opens, a company record no revoked agent wrote, a team organization by the verified log) (KOR-47, ADR-078, ADR-113); `app` is `{app_id,slug}` of the GitHub App a company record holds, else null (ADR-681) |
| `GET /v1/github-identities/{id}` | user | → `{owner_id,owner_kind,primary,record,app}` for an own record or a company record of an organization the caller is an active member of (`app` as in the list, ADR-681); otherwise `404` |
| `PUT /v1/github-identities/{id}` | user | `{owner_id,record,expected_version,key?,app?}` (0 = create) → `{version}`: owner = the caller (sealed under the caller's `CK`, author the caller; a first record becomes primary) or an organization the caller is an active admin of (`403 forbidden` otherwise;
with `key {epoch,wraps}`: a fresh epoch – current + 1 – of the organization's `cred` scope and its wraps for every reader device, the devices of the organization only; the record sealed under it, author the caller, never primary; ADR-078 §1); at most 20 `github` records per owner;
the user's own-identity agent writes as the user's author, also a company record of an organization the user is an active admin of (ADR-082 §9.5);
`app {app_id,slug}` (ADR-681): the public part of the GitHub App the company record holds, kept in `github_app` with this version (a version without `app` removes it, the record's deletion too) - a personal record or a record of a private organization `403 identity_forbidden`, `409 peer_outdated` (`detail.devices`) while an active device of the organization has not announced `github.app`,
a repeat of the stored record with another `app` `400 request_invalid` (`/app`); the `credential.put` audit names `app_id` and `app_slug` |
| `DELETE /v1/github-identities/{id}` | user | → `{}`: deletes the live row of an own record or, by an admin, of a company record (its metadata, its `github_app`, defaults and enablements stay in `row_history`, never `ct`; E-66); defaults naming it are removed; deleting the primary record promotes none |
| `PUT /v1/github-identities/{id}/primary` | user | `{}` → `{}`: an own record becomes the caller's primary `github` record (audit `github.primary`) |
| `PUT /v1/github-identities/{id}/workgroups` | user | `{wg_ids}` → `{}`: the complete list of workgroups of its organization a company record is enabled for (ADR-113 §2; only there may a task choose it, a workgroup make it its default and the organization's default act); active admins of the owning organization (`403 forbidden`);
a personal record or a private organization `403 identity_forbidden`; an unknown record `404`, a workgroup of another organization or an archived one `404`; a workgroup twice `400 request_invalid`; a workgroup taken off the list loses its default naming the record; a non-empty list `409 peer_outdated` while a device of the organization has not announced `github.enablement`;
audit `github.enablement {workgroups,added,removed}`; hint `reconcile` to the organization's devices |
| `PUT /v1/github-identities/{id}/installation` | user | `{installation_id,account_id}` → `{app_id,installation_id,account_id}`: the organization's choice of the installation of the GitHub App its company record holds and the ID of the GitHub account it is on (ADR-1759 §1;
both `null` clears it, one without the other `400 request_invalid`); active admins of the owning organization (`403 forbidden`); a personal record, a private organization or a record without an App `403 identity_forbidden`; an unknown record `404`;
a version of the record that names another App clears it; the hub's provider of the one App mints a token for the organization only while the choice names its configured installation and GitHub names that installation on exactly that account, checked in the background, never in the request; audit `github.installation {app_id,installation_id,account_id}` |
| `PUT /v1/github-identities/{id}/head-read-installation` | user | `{installation_id,account_id}` → `{app_id,installation_id,account_id}`: only while the switch `head_read_installation` is on (else `404`); the organization's authorization of one more installation of the same App, on another GitHub account, for the central builds' branch head read alone (ADR-1778 §9;
both `null` withdraws it, one without the other or the record's own chosen installation or account `400 request_invalid`); the same rights and refusals as `.../installation`, which it does not change; a version of the record that names another App clears it;
the hub verifies it in the background and reads through it only `heads.read` for a repository the organization's current setting lists, never in the request; audit `github.head_read_installation {app_id,installation_id,account_id}` |
| `GET /v1/me/subscriptions` | user | `[?shared=brief]` (SUB-SHARED-BRIEF: every row of `shared` without `mine`, `tasks` and `tasks_truncated`, which the hub then does not read;
another value `400 request_invalid` `/shared`) → `{subscriptions:[{id,owner_id,primary,version,epoch,created_at,updated_at,reading,state,fable_state,duplicate,need}]}` (`need`:
what the record needs before it can be measured again, `{cause,blocker,since}` – `cause` `token_expiring`/`token_expired`/`token_refused`/`renewal_failed`, or `unreadable` for an unreadable reading an older device reported without a need (the hub derives it, no client does), `blocker` `mailbox_missing`/`human_check`/`login_failed`/`manual` or `null` while the platform logs it in itself,
`since` since when – or `null`; kept in `subscription_need` from the measuring device's `quota.need` until a reading without one; SUB-NEED, 05-runner.md §10.6a) (`duplicate`: the primary record's account is already a subscription of one of the caller's organizations, the selection skips it;
HOT-39, ADR-081 §8): every `claude_subscription` record of the caller (newest change first) with its newest reading `{fetched_at,device_id,unreadable,windows:[{window,used_percent,resets_at,severity}]}` or `null` (the primary record's from the owner's quota windows of the newest measuring device, a further one's from `subscription_quota`;
KOR-69, ADR-090) and, with a reading, its `state {usable,binding,release}` by the rule of the summary of `GET /v1/orgs/{org}/quotas` over the windows the reading shows (binding window: highest use of `five_hour`/`seven_day`, a passed reset counting 0, the week on a tie; `release` of an exhausted one or `null`; the primary record also by its latest limit, as that summary counts it;
ADR-081 §6, ADR-091 §3), else `null`; and, with a reading, `fable_state {usable,binding,release}` for using Fable only (ADR-091 §3a): the same rule over the 5 hours, the week and the week of Fable (a `weekly:<model>` window whose model names Fable), the week of Fable binding on a tie, `binding` may be `weekly:<model>`, a used-up window without a known reset blocking too (`release` `null`);
`null` without a reading.
Since 2026-12-15 (ADR-818 §6, "Amendment 2026-12-15") a window of the whole subscription at 100 % or more without a known reset makes `state` not usable as well, with `release` `null`, and makes a token file `exhausted` with `until` `null` in `GET /v1/orgs/{org}/quotas`.
The `cause` of `need` may also be `provider_refused`, which the hub derives, no client does, while the provider refuses the record (a `blocked` limit of `hub.access_limit` that holds, made by a `401`/`403` of a session on it, ADR-818 §6; a further record's by its ID, the primary record's by its owner's key), with `blocker` `manual` and `since` the time of the first such block.
That need is never stored and ends with the block: a further record's with a new version of the record or, unless the block is confirmed, a reading or an answered request that shows its current version works after the block (`access_observation` below);
the primary record's when its owner stores it again or, unless the block is confirmed, with a reading of its current version taken after the block (ADR-818 §6, amendment of 2026-12-16).
A stored need of the measuring device wins over a derived one, and `provider_refused` wins over `unreadable`.
`shared:[{id,via:{pool,orgs},owner_id,reading,state,fable_state,mine:{five_hour,week},tasks:[{task_id,org_id,sessions,last_used_at}],tasks_truncated}]` (ADR-703):
every further subscription record of another owner the caller's sessions may use (the one rule of this list and of the placement, ADR-788) - its use mirror names an organization the caller and its owner are both active members of (2026-12-07),
or the operator's pool while the verified platform log grants the operator's subscriptions to one of those organizations and the owner holds the platform role `operator` -, newest change first, every one (never cut: what a session may be placed on is shown, ADR-788 §2 l; no `shared_truncated`;
one answer carries up to 5000 within the 8 MiB of the signed clients, a caller above it is logged, `shared.SHARED_ANSWER`); `via` the pool and the organizations its use names that the caller and the owner share;
`owner_id` (ADR-754) the owner's user ID while `via.orgs` names one of them - the client shows the owner's member name of that organization, the hub has none -, `null` when only the pool makes it usable; its reading without `device_id` and its states as above;
`mine` per running window (as `five_hour`/`week` of the usage overview) `{since,until,measured,requests,tokens,sessions,token_share,estimated_percent}` of the caller alone (zero without use); `tasks` the caller's tasks with their sessions on it in the running week, newest use first (`last_used_at` the end of the newest five-minute slot, as `last_at` of `by_session`;
only tasks whose workgroup the caller reads, as `readable` of `by_session`; `tasks_truncated` true when the bound of 100 sessions left some out) (at most 100 sessions).
The subscriptions the sessions of an admin's private organization may use through the organizations its owner is an active admin of (ADR-1907, while the switch `admin_private_accesses` is on) are in this list already, through those organizations, since the owner is an active member of each: nothing is added.
Of the owner only `owner_id` of an organization share; no name, no address, nothing of other people but the measured percentage |
| `GET /v1/me/subscriptions/summary` | user | `?names[&since&until&step[&ahead]][&variant=general\|fable]` → `{at,general,fable}`,
with `variant` the other one null (SUB-VARIANT),
each
`{subscriptions:[{key,source,category,provider,verdict,measured_at,by_file,unreadable,state,release,figure:{free_percent,usable,at}\|null,factors:[{window,used_percent,resets_at,free,reset,binds}],uncounted:[{window,used_percent,resets_at}],entry?,program?:{need}}],orders:{least_free:[{key,rank}],usable_again:[{key,rank}]},sections:[{category,…totals,groups:[{provider,…totals}]}],preview:{from,to,x,lines:[{category,provider,values,milestones:[{mark,at}]\|null,held:[{reason,count}]}]},ahead:{…as
preview}\|null,history:{since,until,step,x,lines:[{category,provider,values}]}\|null}`, totals `{headline:{free_percent,accounts,measured_at}\|null,unreadable,counted,view_only,unverifiable,usable,next_release,subscriptions:[{key,free_percent,left}]}`: the figures of "My subscriptions", computed by the hub once (SUB-SUMMARY, ADR-091 §3b–3d as of 2026-12-04);
the page and `agent-platform subscriptions summary` show them as they are and compute none.
The rows: every own record (its reading and `state`/`fable_state` as `GET /v1/me/subscriptions` names them), every subscription of another owner the caller's sessions may use (`shared` of that list, ADR-703:
`source` `shared`, by its ID, category `workspace`, every one (ADR-788), figures only - never its owner, its name or the measuring device) and, for the holder of the platform role `operator`, the token files of the organizations the caller is an active member of and the verified platform log grants (their entries of `GET /v1/orgs/{org}/quotas`, once per label, the newest read).
While the switch `multi_agent` is on (`src/agent_hub/features.json`) the caller's own subscription login of the second agent program is a row as well (`summary.program_rows`), after the own records: `source` `program`, `key` its record's ID, `provider` its family, category `workspace`.
Its reading is the newest the hub keeps of that record in `subscription_quota` (`quota.family`, 05-runner.md §10.6), and its `state` is the rule of a further subscription over that reading with the limit the hub keeps under the family's own key `own:<family>:<owner>`, so a block of that key holds it (`held` `blocked`).
Its `verdict` is the hub's verdict of the first program's own record (`agent_hub.subscriptions.verdict`: stored header with its own kind, author key and signature, CK epoch), since the record is sealed under the owner's CK like the first program's; one that does not verify is `unverifiable`, without state and need, in no figure and never usable.
Only it carries `program {need}`: what it needs as `need` of `GET /v1/me/subscriptions` names it for a record (`provider_refused` while that key is blocked, `unreadable` for an unreadable reading, else null); it asks the caller to act exactly when that need names a blocker, here and in `subscription_requests` of `GET /v1/me/attention/summary`.
Switched off the answer shows nothing of the record; the course's read of the caller's samples still returns the samples written while the switch was on, and the hub drops them, as no row is that record.
The groups of a section, the lines of the preview and the course are per category and provider, so its figure is never in the line of the first program; the totals of a section count every provider of its category.
The figures depend only on the database (owner rule 2026-12-10): the hub decides itself which records verify (`agent_hub.subscriptions.verdict`: stored header, author key and signature, CK epoch;
for a subscription an organization owns the author is a reader of the organization's own key by its verified log and the epoch one of that key, ADR-1892 §2;
ADR-082 §9.14: one that does not is in no figure, never usable); what a client could open or load changes no figure, and `skip` and `unloaded` of older clients are accepted and ignored.
`names` per record with a name `<id>:<key>`, `key` the first 16 hex digits of the SHA-256 of the name in lower case – a token file whose label has that key is that record (its reading when the record has none; not listed again); the clients send `names` only for the holder of the platform role `operator` with a granted organization (nobody else has token files); the names stay sealed.
Category: `workspace` for the primary record, a record whose mirrored use names the pool or an organization, one that does not verify and a token file; `view` for measure only.
Per subscription its one figure (the product of the shares left of its counted windows – 5 hours and week, a token file its fullest window, with Fable also the week of Fable, of the two weeks only the fuller one binds –, 0 while the hub's state counts it as not usable, `at` its release or the reset of its tightest counted window);
totals per category and per category and provider: the headline is the mean of the figures of the subscriptions of the category, `usable` of `counted` ("usable now: x of y"), the next release;
the rank of every subscription in the orders of "Sort by" of the full list `/subscriptions/all` (until ADR-796 "Sorted by" of "My subscriptions") that follow a figure (`orders`, 2026-12-04, `[{key,rank}]` in the order of the ranks, equal values one rank, which the client orders by name: `least_free` by the figure ascending, none last;
`usable_again` usable now first, then by the time it is usable again, an unknown time after them, none last; "alphabetical" is the client's, the names are sealed);
the preview of the next 7 days without further use with the times of 50, 75 and 100 % and per line the subscriptions that do not recover without an action (`held`, per reason `blocked` or `unknown_release`: they count at now and leave the line just after it; ADR-091 §3d as of 2026-12-12);
with `since` (required for it), `until` (default now, at most 92 days) and `step` (at least 300 seconds, at most 400 steps) the course per line and step (ADR-091 §3c, from the samples of `subscription_sample` and `operator_sample`, 90 days: each step at its end, now for the step that holds now;
a step without a measurement of the line in it or at most 30 minutes before its end is null, and so is a step that starts after the hub's now), and with the course `ahead` (seconds, at most 92 days) `ahead`: the preview again, as long as the chart's range (the page reads the range and one step more with `ahead=R`, ADR-091 §3d; null without `ahead`).
Each item of `held` also names its subscriptions in `subscriptions`, their keys as `subscriptions[].key` names them, in the order of the list, and `count` is their number; an older hub sends no `subscriptions`.
Beside `at` the answer carries `owner_requests {count, subscriptions}`, once for both variants: the keys of the subscriptions that ask the caller to act, as `subscriptions[].key` names them, in the order of the rows, and their number (`summary.owner_keys`).
They are every own record the hub verifies whose `need` names a blocker (the need of `GET /v1/me/subscriptions`, `provider_refused` included) and every token file of the answer that cannot be read; a record that takes a token file's reading keeps its own, and a subscription of another owner never asks the caller.
The figure "Action needed" of the page is the number of the page's rows whose key the hub names there, and its list "Waiting for your login or check" shows exactly those rows; an older hub sends no `owner_requests`.
`subscription_requests` of `GET /v1/me/attention/summary` counts by the same rule, without the keys of the sealed names, so there a token file is never taken for the record of its name.
While the switch `urgency_quota_pause` is on (`src/agent_hub/features.json`) the answer also holds `urgency_holds` `{thresholds:{low,normal,high},orgs:[{org_id,held,general,fable}]}` (ADR-1148 §7).
Per organization the caller is an active member of that holds at least one task now, by ID, `held` counts the tasks in the workgroups the caller reads whose main session the urgency rule holds now, and `general` and `fable` are the organization's kept figure in each variant as a plain number from 0 to 100, null when the organization has none or the kept one is five minutes old or older.
The workgroups are those of every task count of the start page (`wg:read`, `agent_hub.attention.read.readable_workgroups`), so `held` matches the tile "Paused" it links to and names nothing of a workgroup the caller cannot read.
An organization without such a held task is left out, so the list stays as short as the page's line; the most held come first, then by organization ID.
The figures are those the hub keeps (`hub.urgency_figure`: both variants computed every 60 s by the job `urgency.sweep`, the only writer), the ones the rule judges by, never computed at the request, so each is at most about a minute old.
The organization's figure is the headline of `workspace` over the subscriptions the sessions of that organization may use - the further subscriptions the one rule releases for it and, while it is granted, the operator's token files, never an own subscription of a member (`summary.org_rows`, `summary.org_figure`); every member sees it, also one without the platform role `operator`.
Amended on 2026-12-21 ([ADR-1148](../adr/1148-pause-tasks-by-urgency-when-free-subscription-quota-is-low.md), section "Amendment of 2026-12-21"): while the organization has a live main session on a device, a further subscription counts only when its owner's records one of those devices opens (`urgency.rule.DEVICES`, `summary.org_rows` with `devices`).
Without such a session every further subscription counts as before.
While the switch is off the field is absent.
The answer holds figures only, never the samples, so it stays below the 8 MiB the signed clients accept for 200 own subscriptions, 1000 token files and up to 5000 subscriptions of other owners (about 1.1 KB an item; ADR-788: those are never cut, a caller above 5000 is logged, `shared.SHARED_ANSWER`) (the paging `cursor` of the removed raw history is not needed).
Malformed query: `400 request_invalid` with the pointer |
| `GET /v1/me/subscriptions/usage` | user | `?period=five_hour\|week\|range[&since&until][&session][&task]` →
`{period,since?,until?,subscriptions:[{subscription_id,owner_id,primary,own,workspace,since,until,measured:{used_percent,resets_at,fetched_at}\|null,total\|null,people:[{user_id,requests,input_tokens,output_tokens,cache_read_tokens,cache_write_tokens,tokens,sessions,token_share,estimated_percent,by_session:[{session_id,task_id\|null,readable,wg_id\|null,org_id\|null,first_at,last_at,requests,input_tokens,output_tokens,cache_read_tokens,cache_write_tokens,tokens}],by_session_truncated?}]}]}`:
who used how much of which Claude subscription (KOR-75, ADR-103).
`by_session` (ADR-103 §5): the person's sessions on the subscription in the span, the latest use first, at most 500 (`by_session_truncated: true` when cut); `readable` with `wg_id` and `org_id` (else null) when the caller reads the session's workgroup, so the client may open the task's title; times exact to five minutes.
`session`/`task` (UUIDs, `400 request_invalid` otherwise) keep only that session's or that task's sessions in `by_session` and leave out every person and subscription without such use; the figures stay those of the whole span.
`five_hour`/`week`: the running window of each subscription by its newest reading (`measured`), else the last 5 h / 7 d (`measured` null); `range`: `since` required, `until` default now, at most 92 days, `measured` null.
Every own subscription with every person and the `total`; every subscription of the caller's workspace (ADR-896: another owner's that the caller's sessions may use through one of the caller's organizations, the scope of `shared`) when anybody used it in the span, with `workspace: true`, every person of its use by the sessions of those organizations and the caller's own use, and their `total`;
any other subscription of another owner only when the caller used it in the span, with the caller's row only and `total` null.
`token_share` is over the tokens of everybody on the subscription.
`estimated_percent` = `token_share` × `measured.used_percent` (an estimate; null without `measured`).
`people` and `people_total` (ADR-103 §7, the owner's decision of 2026-12-11; contract change USAGE-PER-PERSON): every person listed in any entry once, the most consumed first – the sums of the counts, `sessions` (distinct), `quota_percent` (the sum of the person's `estimated_percent` over the subscriptions with a measured window:
consumption in percent of one subscription's quota, 100 = one full window; null without one, always for `range`), `quota_share` (of everybody's `quota_percent`), `token_share` (of everybody's tokens) and `subscriptions` (`subscription_id`, `tokens`, `token_share`, `estimated_percent` per subscription the person used, the largest estimated share first);
`people_total` their count, sums, distinct sessions and summed `quota_percent`.
Under `session`/`task` the people are built from the entries the filter keeps: a person left out of one entry and kept in another counts only the entries the person is kept in, and `quota_share`, `token_share` and `people_total` are over the people kept.
Malformed query: `400 request_invalid` with the pointer |
| `GET /v1/me/subscriptions/usage/hours` | user | `?since[&until][&minute]` → `{since,until,minute,hours:[{start,tokens}],lines:[{category,provider,tokens:[…]}]}`: the token use per hour, from which the bar chart "Token use per hour" of "My subscriptions" is drawn (SUB-HOURS, ADR-896).
Per hour the sum of the four token counts of the rows of `hub.subscription_usage` of the subscriptions the page lists – every row of a subscription the caller owns, every row of a subscription of the caller's workspace by the sessions of its workspace organizations and the caller's rows on it – and of the caller's own rows on any other subscription of another owner,
so the hours of an answer add up to the overview's `total.tokens` of its own and workspace subscriptions plus the caller's `tokens` on the others for the answer's span (`period=range` from the answer's `since`, the start of the first hour, to its `until`).
`lines` splits them by the lines of the course "net free": `workspace` (an own record that is primary, whose use names the pool or an organization or that does not verify by the hub's own verdict, and every workspace subscription) and `view` (every other own record), each listed when its category holds a subscription the page lists, in that order,
and `other` (the caller's own use of subscriptions the page does not list) last, only when it holds tokens; `provider` `claude`; one value per hour of `hours`; `hours[].tokens` is their sum.
A token file of a platform device has no rows there, adds nothing and makes no line.
The span as `range` of the usage overview (`since` required, `until` default now, at most 92 days); `minute` (`0` to `55` in steps of 5, default `0`) the minute after the full UTC hour at which the viewer's hours begin (`30` at UTC+05:30).
`since` of the answer is the start of the hour that holds the requested `since`; every hour from it that begins before `until` is listed, oldest first, also an hour without use (`tokens` 0); a five-minute slot lies in exactly one hour, the last hour counts only the slots before `until`.
Numbers only: no person, session or subscription.
Malformed query: `400 request_invalid` with the pointer.
While the feature `workspace_usage` is on the web client reads `GET /v1/orgs/{org}/usage/hours` of the active organization instead, which counts every session of the workspace on any access, token files included (ADR-896 §8) |
| `GET /v1/orgs/{org}/usage/hours` | org:member | `?since[&until][&minute]` → `{since,until,minute,total,hours:[{start,tokens}],people:[{user_id,total,tokens:[…]}],categories:[{category,total,tokens:[…]}],people_rest:{count,total,tokens:[…]}\|null,categories_rest:{count,total,tokens:[…]}\|null}`:
the token use per hour of a whole workspace (WS-HOURS, ADR-896 §8), only while the feature `workspace_usage` is on (off: `404 not_found` like an unknown path).
Per hour the sum of the four token counts of every row of `hub.token_usage` of the organization's sessions – every `usage` item on any access, attributed to the person whose prompt caused it, else the session's owner (the rule of `subscription_usage`) –; a person's use in another organization never counts.
`people`: one line per person who used tokens in the span, the largest `total` first (then by ID); `categories`: one line per access kind that holds tokens, in the order `pool` (the operator's subscriptions and token files), `shared` (a member's subscription released to the organization), `own_subscription`, `own_key` (a member's API key), `platform` (the platform's model access),
`unknown` (an older runner that names no access); every line one value per hour of `hours` and its `total`; the lines of each split add up to `hours[].tokens`, the hours to `total`.
A bar has at most four parts (the four series colours of the web theme): `people_rest` / `categories_rest` is the hub's sum of every line after the first three of a split with more than four lines (`count` ≥ 2 lines, their `total` and tokens per hour), null while the split has at most four; the first three lines and it add up to the hours as well.
Per organization: the subscription part equals the use by this organization's sessions that `GET /v1/me/subscriptions/usage` shows (that answer has no organization filter, so for a person active in several organizations it shows more); the use on any other access comes on top.
The span, `minute` and the hours as `GET /v1/me/subscriptions/usage/hours`.
Every active member reads it; anybody else, an unknown or a malformed organization `404 not_found`.
Read log `read.org.usage.hours`.
Malformed query: `400 request_invalid` with the pointer |
| `GET /v1/subscriptions/{id}` | user | → `{owner_id,primary,record}` for an own subscription record, or one of an organization the caller is an active admin of while the switch `org_subscriptions` is on (ADR-1892); otherwise `404` |
| `GET /v1/subscriptions/{id}/limits` | user | `?cursor` → `{subscription_id,primary,version,at,limits:[{id,at,kind,status,model,reason,identity,until,session_id,task_id,readable,wg_id,org_id,device_id,end:{cause,at}}],next_cursor}` (SUB-LIMITS).
The history of the limits the hub made of an own subscription record (`hub.access_limit`, ADR-818 §6), newest first (`at`, then the limit's ID), at most 50 a page, `next_cursor` null on the last page; read from the database at request time.
The access key is the record's ID, for the primary record `own:<owner>`.
`kind` is `blocked`, `exhausted`, `deferred`, `refused_model` or `runner_refused`.
`status` is the status of a refusal of the same session and access at the same time, kept in the same push as the limit, the one whose effect is the limit's kind first (`401`, `403`, `429`, `402`, `model_not_in_plan`; a `success` row of the same push is never taken), null for a refusal of the runner's own check; the provider's error text is stored nowhere and not part of the answer.
`identity` is the record version the limit was made for (null for the primary record's).
`end` is null while the limit holds, else what ended it first: `until` (its time passed), `reading` or `success` (`hub.access_limit.ended_by`; an end without it: `version` for the primary record's block, else `reading`) or `version` (a new version of the record).
A new version of the record also ends an `exhausted` mark of the primary record, unless the hub can tell it is a login of the same account (a device's renewal, or an upload naming the account the current version's upload named): its `end` is `version` from `hub.access_limit.ended_by` (ADR-818 §6 amendment 2026-12-17).
The time of an end by a new version is the write of the next version while the record still holds that version; after a later version it is kept nowhere a reader reads, so `at` is null, and an end at or before the write of the current version is named instead, since it may have come first.
That holds for an end the hub infers from a new version; an `exhausted` mark a new version ended keeps the time of that write, or the mark's own `at` when that is later, in `hub.access_limit.ended_at`, and `at` names it also after later versions.
A limit made for a version the record does not hold - a greater one than the record's, one that is no plain version number, or an older one when the record's current version was written before the limit was made - does not hold (as the hub decides with it): `end` is `other_version` with `at` null, a greater one until the record reaches that version.
A current version written at the very time the limit was made counts as written after it.
`readable` tells whether the caller reads the session's workgroup (`by_session` of `GET /v1/me/subscriptions/usage`); `wg_id`, `org_id` and `device_id` only then.
Only the record's owner reads it: any other caller, an unknown or a malformed ID `404 not_found`; a cursor the hub did not make `400 request_invalid` at `/cursor`.
Read log `read.subscription.limits` |
| `PUT /v1/subscriptions/{id}` | user | `{record,expected_version,use?:{pool,orgs}}` (0 = create) → `{version}` (`use`: the plaintext mirror of the sealed use, ADR-090 §3; absent: the mirror stays): an own further subscription sealed under the caller's `CK`, author the caller or its own-identity agent; a new record is never primary;
the primary record is `403 forbidden` (it is written through `PUT /v1/me/credentials/claude_subscription`); at most 200 records per user, the primary one included (`size_exceeded`; 40 until 2026-12-04).
While the switch `org_subscriptions` is on (ADR-1892) an active admin writes a subscription of the organization the same way, sealed under the organization's current credential epoch, and creates one with `org_id` |
| `DELETE /v1/subscriptions/{id}` | user | → `{}`: deletes the live rows of an own subscription record (also the primary one) and its reading; their metadata and readings stay in `row_history`, never `ct` (E-66) |
| `PUT /v1/subscriptions/{id}/addresses` **(ADR-1892 §6c)** | user | `{addresses:[{org_id,epoch,sealed}]}` (1-50) → `{written}`: the e-mail address of a subscription record sealed for the members of each named organization (04-crypto.md §4.4d), appended to `hub.subscription_address` in one statement.
The record is a `claude_subscription` or a login of the second program; the newest row of a record and organization is its current address.
The owner writes a person's own record for organizations the owner is an active member of; an active admin writes a record its organization owns for that organization; every other caller, an unknown or a malformed ID `404 not_found`.
An organization that is no target, named twice, an epoch other than the organization's current one or a sealed text of another length `400 request_invalid` naming the item (`/addresses/<n>/...`).
A login with a new account (`PUT /v1/device/subscriptions/{id}` with `request_id`) clears the stored addresses of the record in its transaction; renewals and re-seals keep them; every row keeps its author and time (`author_id`, `written_at`), and the table is append-only.
A login stored through `PUT /v1/device/credentials/{owner}/{kind}` of a subscription kind with `request_id` clears them the same way |
| `GET /v1/orgs/{org}/subscriptions` **(ADR-1892, switch `org_subscriptions`)** | org:admin | → `{subscriptions:[subscription_row],program_records:[{kind,record}],rotation_due,owner_requests}`: its subscriptions as the own list has them, for every admin; `rotation_due`: a holder of the current epoch reads no more;
`owner_requests {count,subscriptions}`: the ones waiting for an admin (the tile's rule).
`program_records` (ADR-1882 as amended on 2026-12-21): the organization's primary `openai_subscription` record, at most one, sealed as stored, which an admin's client lists and seals again with every rotation of the organization's key.
`?records=sealed` (ADR-1892 §6c) adds `records:[{id,record}]`, every subscription record of the organization sealed as stored (one statement, at most 200), and `addresses:[{id,kind,sealed:[sealed_subscription_address],due:[org]}]` (three statements).
`addresses` names the addresses of its records and of its login of the second program sealed for its members, with the organization when one is due, so an admin's client opens them with one request to seal their addresses for the members; another value `400 request_invalid` (`/records`).
Anybody else, an unknown or a malformed organization `404 not_found`; read log `read.org.subscriptions` |
| `POST /v1/orgs/{org}/subscription-transfers` **(ADR-1892)** | org:admin | `{id,direction,filter,subscriptions}` → `{transfer,items}`: records a job that moves the caller's own further subscriptions to the organization (`to_org`) or, as the rollback, the organization's subscriptions the caller moved there back to the caller (`to_user`); it moves nothing itself.
A record the caller may not move that way is `400 request_invalid` at `/subscriptions`; a repeat of a stored job (the same direction, filter and records) is answered with it, also one that runs at the same time, another job under the same ID `409 id_conflict`.
The caller's one primary `openai_subscription` record moves the same way (ADR-1882 amendment of 2026-12-23): towards an owner that holds one already `409 conflict` with reason `exists`; while a pending item of another job reserves the login `409 conflict` with reason `duplicate` and that job's `transfer_id` (the caller goes on with it).
A start releases a reservation that cannot finish any more - the item older than an hour (`orgowned.RESERVATION_S`), its job's starter no active admin of its organization, or its job towards another organization -: the item ends `failed` with reason `released`; audit `subscription.transfer_start` (a release `subscription.transfer_item`) |
| `GET /v1/orgs/{org}/subscription-transfers` **(ADR-1892)** | org:admin | → `{transfers}`: the 20 newest jobs without items; read log `read.org.subscription_transfers` |
| `GET /v1/orgs/{org}/subscription-transfers/{id}` **(ADR-1892)** | org:admin | → `{transfer,items}`: one job with every item (`pending`, `done`, `failed` with the client's reason); read log `read.org.subscription_transfer` |
| `PUT /v1/orgs/{org}/subscription-transfers/{id}/items/{subscription}` **(ADR-1892)** | org:admin, the job's starter | `{record,expected_version}` or `{failed}` → `{state,version?}`: stores the record sealed for the new owner under its current epoch (same ID, the next version, author the caller or its own-identity agent).
The record moves with its mirrors to the new owner; `{failed}` ends a pending item `failed` instead and answers the state of one that is no longer pending (`done` or `failed`), which stays; an item the job does not have is `404 not_found` (also for a record).
A done item answers its version again; a record that changed owner since, one that is gone and an item a start released `409 conflict` with reason `transfer_item_moved`.
For the primary `openai_subscription` record an organization that logged one in since is `409 conflict` with reason `exists`, and a renewal stored since `409 version_conflict` (the client seals the renewed version); audit `subscription.transfer_item` |
| `POST /v1/orgs/{org}/credentials/rotate` **(ADR-1892)** | org:admin | `{epoch,wraps,records}` → `{epoch,records}`: the next epoch of the organization's credential key with a wrap for every reader (assigned devices, active admins, their agents) and every record of the organization sealed again under it.
All or nothing: a missing, extra or stale record is `409 version_conflict`; audit `credential.rotate` with `owner_kind` `org` |
| `GET /v1/me/mailboxes` | user | → `{mailboxes:[{id,owner_id,primary,version,epoch,created_at,updated_at,use,write}]}`: every `mailbox` record of the caller (newest change first) with the mirror of its release `use {wgs}` or `null` (KOR-74, ADR-099 §2) and the writing settings `write {business, confirm}` (ADR-904 S2a; both false without a row) |
| `PUT /v1/mailboxes/{id}/write` **(ADR-904 S2a)** | user | `{business, confirm}` → `{write}`: the settings of the writing operations on an own mailbox (`business`: it serves every task of a workgroup it is released to, else it is personal, decision 13;
`confirm`: every `mail.send` waits for the owner's confirmation, decision 8, optional - the semantics of `PUT /v1/vault/items/{id}/send`: every later send waits for the user who switched it on, here always the mailbox's owner, held in the one hold of both stages and decided through `GET /v1/me/vault-confirmations` and `PUT /v1/vault/items/{id}/confirmations/{operation}`);
both replaced, a repeat changes nothing; another person's mailbox `404`; audit `mail.settings` |
| `GET /v1/mailboxes/{id}` | user | → `{owner_id,primary,record}` for an own mailbox record; otherwise `404` |
| `PUT /v1/mailboxes/{id}` | user | `{record,expected_version,use?:{wgs},login?}` (0 = create) → `{version}`: an own mailbox sealed under the caller's `CK`, author the caller or its own-identity agent; `login: false` marks a mailbox with the provider's own sign-in (ADR-904 S2c), which never becomes primary and is refused for the primary record (`400 request_invalid`, pointer `/login`);
a user's first mailbox without `login: false` becomes primary (the mailbox of the automatic login, `/v1/me/credentials/mailbox`), further ones never; also the primary record may be written here; `use`: the plaintext mirror of the sealed release (at most 50 workgroups the caller has access to, else `403 forbidden`; `wgs:[]` removes it; absent: the mirror stays);
at most 200 records per user (`size_exceeded`; 100 until 2026-12-04) |
| `DELETE /v1/mailboxes/{id}` | user | → `{}`: deletes the live rows of an own mailbox record (also the primary one) and its mirror; their metadata stays in `row_history`, never `ct` (E-66) |
| `GET /v1/me/personal-rules` | user | → `{personal_rules:[{id,owner_id,primary,wg,version,epoch,created_at,updated_at}]}`: every `personal_rules` record of the caller (newest change first), never the text: the general record of ADR-344 (`primary`, `wg` null) and the records of one workgroup with the mirror of their workgroup (ADR-478 §3) |
| `GET /v1/personal-rules/{id}` | user | → `{owner_id,wg,record}` for an own record of a workgroup; otherwise `404` (also for the general record, which `/v1/me/credentials/personal_rules` reads) |
| `PUT /v1/personal-rules/{id}` | user | `{record,expected_version,wg}` (0 = create) → `{version}`: an own record of the workgroup `wg` sealed under the caller's `CK`, author the caller or its own-identity agent, never primary; `wg`: the plaintext mirror of the workgroup sealed in the record, one in which the caller has explicit access (else `403 forbidden`;
the read an org admin inherits is none); one record per user and workgroup and never the ID of the general record (else `409 id_conflict`); a repeat of the stored record is answered unchanged and leaves the mirror, under another `wg` it is `409 id_conflict`; at most 200 `personal_rules` records per user (`size_exceeded`); audit `credential.put` with `wg_id` (ADR-478 §3) |
| `DELETE /v1/personal-rules/{id}` | user | → `{}`: deletes the live rows of an own record of a workgroup and its mirror (the general rules apply there again; the record stays whole and sealed in `row_history`, the user's own text, E-66); audit `credential.delete` with `wg_id`; the general record: `404` |
| `GET /v1/vault/items` **(ADR-904 S1a)** | user | `?scope=cred\|wg\|org&scope_id=&before=&limit=` → `{items:[vault_item],next_before,counts:{items,revoked}}` (`counts` S1e: the hub's figures of the whole collection on every page - every item and the revoked ones among them, counted in SQL, so the web counts nothing):
one page of the items of one collection of the agent vault (ADR-101), newest first (`created_at`, then ID descending; a change does not move an item) - always paged (ADR-086 §2, `agent_hub.events.paging`; no cap, a collection holds any number of items, KONZEPT A5): `limit` 1-200 (default 50), `before` the `next_before` of the previous page (null at the end), a malformed one `400 request_invalid`;
each `{id,scope,scope_id,org_id,kind,version,epoch,expires_at,policy:{wgs,tasks,tools},policy_set_at,created_at,created_by,updated_at,updated_by,revoked_at,record}` (`record`: `04-crypto.md` §4.4a); readers: the owner of a personal collection (`cred`, `scope_id` the caller; another user `404`), readers of a workgroup, members of an organization - the holders of the collection's key;
an unknown scope `404` (read resource `vault.items`) |
| `GET /v1/vault/items/{id}` **(ADR-904 S1a)** | user | → `vault_item` for an item the caller reads as above; otherwise `404` (read resource `vault.item`) |
| `PUT /v1/vault/items/{id}` **(ADR-904 S1a)** | user | `{record,expected_version,expires_at?}` (0 = create) → `{version}`: a version of an item in the collection its header names, sealed under that collection's current epoch (`400 epoch_stale`), signed by the caller or its own-identity agent (header `author`);
writers: the owner of a personal collection (another user `404`), writers of a workgroup, admins of an organization (`403 forbidden`); `400 request_invalid` for another ID in the path (pointer `/record/header/id`) or a version that is not `expected_version + 1`; `409 id_conflict` for an ID of another collection or kind, `409 version_conflict` with `expected`, `409 conflict` with reason `revoked`;
a repeat of the stored bytes and expiry is answered with the stored version; `expires_at` the expiry of this version (absent: none); a new item gets the default policy (a workgroup's: its workgroup, else none); audit `vault.put` `{scope,kind,version}` |
| `PUT /v1/vault/items/{id}/policy` **(ADR-904 S1a)** | user | `{policy:{wgs,tasks,tools}}` → `{policy}`: who may use the item (ADR-101 decision 4) - `wgs` the workgroups whose tasks may (at most 50), `tasks` tasks of those workgroups or null (every task; at most 100), `tools` from `browser`, `mail`, `web_request`, `ssh`, `totp`, `test_env`, `work_env`, `vm_file` (S1c) or null (every tool);
writers as for `PUT`; a personal item only to workgroups of the owner's private organization (private, created by the owner, no other user a member - the check of the hosted orchestrator) in which the owner is the only member with write access now and that has no active write release to support (ADR-096) - never to a workgroup of a team organization (`403 forbidden`;
ADR-904 decision 13, E-72 point 1B), a workgroup's only to its workgroup, an organization's only to its workgroups, a task only of a named workgroup and no name twice (`400 request_invalid` with the pointer); a revoked item `409 conflict` (reason `revoked`); an unchanged policy is a repeat;
audit `vault.policy` `{wgs,tasks,tools}` (counts and the tool names, comma-separated: `""` for `tools: []`, no tool may use it) |
| `POST /v1/vault/items/{id}/revoke` **(ADR-904 S1a)** | user | `{}` → `{revoked_at}`: writers as for `PUT`; a mark, never a delete (E-66): from then on no device gets the item and no write or policy is taken; a repeat answers the first revocation; audit `vault.revoke` `{kind,version}` |
| `PUT /v1/vault/items/{id}/vm` **(ADR-904 S1c)** | user | `{task_id\|null, minutes?, confirm?}` → `{vm:{task_id,until,set_by,confirm,sessions}\|null}`: the release of the item into the work and test VMs of one task (ADR-904 decision 3; tools `work_env`, `test_env`, `vm_file`, and `ssh` since S1d) for `minutes` 1-480 (default 480), or its end (`task_id` null; a repeat of the end is a no-op);
one release per item, a new one replaces it; writers as for `PUT`, and the caller owns the task and is the only member with write access to the task's workgroup with no write release to support (`store.vm_writer`: in any organization for a workgroup's or organization's item; for a personal item only in the owner's private organization, the check of decision 13) - else `403 forbidden`;
an unknown task `404`; a revoked item `409 conflict` (reason `revoked`); `vault_item` carries it as `vm`; the use (`POST /v1/device/vault/items/{id}/use`) of a VM tool without a release that names the session's task, has not ended and was set by the task's owner, or once the workgroup has another writer or a write release to support, is `403` with reason `vm`;
`confirm` (S1d, default false, never on by itself, E-11) asks for the owner's confirmation of each session before the tool `ssh` serves it, and a new release starts with `sessions` empty; audit `vault.vm` `{released,minutes,confirm}` with the task |
| `PUT /v1/vault/items/{id}/vm/sessions/{session}` **(ADR-904 S1d)** | user | `{}` → `{vm}`: the owner who set the release confirms one session of the released task for the tool `ssh` (ADR-904 decision 9);
writers as for `PUT` (another user `404`), a release another user set `403 forbidden`, no release or an ended one `409 conflict` (reason `vm`), a session of another task, unknown or ended `404`, a revoked item `409 conflict` (reason `revoked`); the release keeps the newest 16 confirmations, a repeat changes nothing; audit `vault.confirm` `{sessions,confirm}` with the task and the session |
| `PUT /v1/vault/items/{id}/send` **(ADR-904 S2b)** | user | `{confirm}` → `{send:{confirm,set_by}}`: a writer of a `telegram_account` item switches the owner's confirmation per message of `telegram.send` on (every send with the item then waits for the caller, `set_by`) or off (ADR-904 decision 8; optional, never by default, E-11);
writers as for `PUT` (another user's personal item `404`), another kind `409 conflict` (reason `kind`), a revoked item `409 conflict` (reason `revoked`); a repeat changes nothing; audit `vault.send` `{confirm}` |
| `GET /v1/me/vault-confirmations` **(ADR-904 S2b; S2a)** | user | → `{confirmations:[{operation_id,subject,item_id,task_id,session_id,org_id,wg_id,asked_at,until,allow,decided_at}]}`:
the sends the hub holds for the caller's confirmation now (undecided, not run out, the operation still `accepted` or `executing`), one per operation and subject, newest first, at most 100 - the one hold of both stages (`agent_hub.vault.hold`):
`subject` `vault_item` a `telegram.send` with the item `item_id` (S2b), `subject` `mailbox` a `mail.send` with the mailbox `item_id` held for its owner (S2a); the message (chat and text, or recipients, subject and body) stays in the operation's sealed parameters |
| `PUT /v1/vault/items/{id}/confirmations/{operation}` **(ADR-904 S2b; S2a)** | user | `{allow}` → `{confirmation}`: the user a held send waits for confirms or declines it - the one decision of both stages, `{id}` the hold's subject: a vault item (writers as for `PUT`) or, for a held `mail.send`, an own mailbox record (another person's `404`); a send held for another user or unknown `404`;
the same decision again changes nothing; another decision of a decided one `409 conflict` (`decided`), one that ran out `409 conflict` (`expired`); audit `vault.decision` (a vault item) or `mail.confirm` (a mailbox, target the record) `{operation_id,allow}` with the task and the session |
| `PUT /v1/github-defaults/{scope}/{scope_id}` | user | `{identity_id\|null}` → `{}`: default of an organization (`scope` `org`: admins) or workgroup (`wg`: admins of its organization and writers of the workgroup); only company records of that organization, never in a private organization, for a workgroup only one enabled for it (`403 identity_forbidden`, ADR-113);
`409 peer_outdated` as for tasks; audit `github.default` |

### 4.9 Whiteboards and notifications

- Endpoint: (write) `POST /v1/events` with `whiteboard.*`
  - Right: see `04-crypto.md` §4.3
  - Request → Response: `notify:true` allowed only on `whiteboard.entry`
- Endpoint: `GET /v1/whiteboards`
  - Right: org:member (org level) / wg:read
  - Request → Response: `?org=&wg=&task=&level=` → entries `{entry_id,author_id,created_at,updated_at,deleted,latest_event:{scope_id,scope_seq}}` newest first
- Endpoint: `GET /v1/whiteboards/{entry}/history`
  - Right: same
  - Request → Response: → all events of the entry ascending (at most 10 000, `truncated`); `?before=<scope_seq>&limit=` (optional): one page newest first `{events,next_before}`
- Endpoint: `GET /v1/notifications`
  - Right: user
  - Request → Response: `?before=&limit=&account=1&unread=1` → newest first; `unread=1`: only the unread rows; each row with the hub's `detail` and `target` (below)
- Endpoint: `POST /v1/notifications/read`
  - Right: user
  - Request → Response: `{ids:[…]}` or `{all:true}` → `{unread}`: the caller's unread count after the marking (as `unread_notifications` of `GET /v1/me`)
- Endpoint: `GET /v1/push/key`
  - Right: user
  - Request → Response: → `{public_key}` (b64u of the hub's VAPID P-256 point, RFC 8292; created on first use, used for nothing but push)
- Endpoint: `GET /v1/me/push-subscriptions`
  - Right: user
  - Request → Response: → `{subscriptions:[{subscription_id,service,created_at,last_used_at,endpoint_sha256}]}` oldest first; never the endpoint
- Endpoint: `POST /v1/me/push-subscriptions`
  - Right: user
  - Request → Response: `{endpoint,keys:{p256dh,auth},lang}` → `{subscription_id}`; upsert by endpoint (the same browser keeps its ID and moves to the user signed in); `https` on a known push service only, keys a P-256 point and a 16-byte secret, else `400 request_invalid`; at most 20 per user, the one stored least recently gives way
- Endpoint: `DELETE /v1/me/push-subscriptions/{id}`
  - Right: user
  - Request → Response: → `{}`; an unknown or foreign ID is `404 not_found`

The kind `model.access_none` (2026-12-14) has the detail `{until}`, the release until which no subscription of the organization is usable (null while nobody knows it), opens the organization's home (`org`) and is pushed with the variant `no_access`.

Detail, target and unread count (rule E-58: computed once, by the hub, `agent_hub.notifications.view`): every
notification row keeps its content-free `ref` for older clients and carries `detail`, the hub's split of `ref` per
kind (`notification_detail` of `contracts/api/objects.json`: `task.attention` `{category,reason,occasion}`,
`model.switched` `{from,to,until}`, `agent.account_change` `{action,agent,target}`, `operator.request` `{reason,org}`,
`support.release` `{change}`, `support.people` `{change,user}`, `subscription.attention` `{blocker,subscription,cause}`,
`task.reply` `{completed,entry?}`, `skills.failed` `{setting,error}` (ADR-433), `monitor.alert` `{event}` (ADR-940), `host.waiting` `{operation}` (ADR-904
stage S4b: a session waits for the owner's laptop bridge; opens the task, pushed with the variant `laptop`), `message.direct` `{from,message}` (ADR-1050),
`milestone.at_risk`, `milestone.overdue`, `milestone.reached` `{milestone,seq}` (ADR-1049, target kind `milestone` `{kind,org,milestone}`), a single ID as `{entry}`, `{prompt}`, `{subject}`, `{admin}`, `{wg}`, `{person}`,
`{}` without a reference; the kinds of work management below: `task.assigned` `{by}`, `task.status` and `task.changed`
`{by,fields}`, `task.mentioned` `{by,event}`, `task.due` `{day}`; null for a `ref` of another form), and `target`, where opening it leads (`{kind,org?,wg?,
task?,level?,subscription?,with?}`, kinds `board`, `task`, `org`, `members`, `devices`, `workgroups`, `workgroup_settings`,
`settings`, `subscriptions`, `messages` (`{kind,org,with}`: the conversation with the sender of a direct message,
ADR-1050) and `org_skills` (`{kind,org}`: the page "Organization skills" `/o/:org/skills`, which
shows the active organization, so the client makes `org` the active one first, ADR-433 §6)).
Clients split no `ref` and decide no target themselves; only the web client's own check
that a support person who is no member of the organization opens the support area stays with the client (it verifies
membership from the signed log).
The unread count is the hub's as well: `unread_notifications` of `GET /v1/me`, `unread`
of the answer of `POST /v1/notifications/read` and of every `notification` frame (the recipient's count read after the
commit of the row, once per recipient, and the same number as the row's push payload); clients show the latest and
count nothing themselves.

Notification fan-out on `whiteboard.entry` with `notify:true`: recipients = all users with read right on the
level (org level: org members; wg/task level: wg readers) except the author; each gets a `notification` row and
an SSE frame.
Active sessions in scope (org level: all non-stopped sessions of the org; wg level: of the wg;
task level: of the task) get a content-free ping through their device (`ping` hint, §6.2).

Requests (ADR-079 §4, rule E-05): when a task's attention record enters `credit_empty`, or `device_missing` while the
task waits `platform_access_required`, every user with the platform role `operator` gets `operator.request` (account
level, `org_id` null, `ref` = `<reason>:<org id>`; once per organization and occasion, not while an earlier request of
the same reason is unread); while a task waits `no_device`, every admin of the organization except the task owner gets
`device.needed` (`ref` = the workgroup; once per workgroup while unread).
A stored model credential of a user lets the
user's tasks that failed `model_access_unavailable` continue: the hub creates the next attempt of each, which takes
over the undelivered prompts (`PUT /v1/me/credentials/{kind}`, `PUT /v1/device/credentials/{owner}/{kind}`).

Other notification rules: `task.idle` to the task owner when the main session goes `working → idle` after at least 10 s of `working`, unless the task's attention record is `needs_decision` or `blocked`; `task.failed` to the owner when the task becomes `failed`, unless its attention record is `needs_decision` (then `task.attention` says more);
a record that shows an open question or approval (`needs_decision/question`, `needs_decision/approval`) does not hold back `task.failed` (ADR-076 addendum 2026-12-14);
`task.attention` (KOR-39) to the task owner when the task's attention record enters `needs_decision` or `blocked` (not for a `blocked` record of a failed task, which `task.failed` covers), once per occasion and, for a further occasion of the same task, only once the previous `task.attention` of that task was read (`ref` = `<category>:<reason>:<seq>`;
workgroup-wide causes `device_missing`, `device_unreachable`, `no_capacity` once per owner, workgroup and reason while the previous one is unread, `ref` = `<category>:<reason>:wg`), while the owner reads the workgroup (for `needs_decision/assigned` to the person the task was captured for instead, ADR-351);
`task.reply` (ADR-351) on a task assigned to another person than its owner: a new task-level whiteboard entry without `notify` (`ref` = the entry, in the storing transaction) and the close of the task (`ref` = `completed`) reach owner and assignee except the author or closer (the user of an agent), each while it reads the workgroup; `invite.accepted` to the inviting admin;
`subscription.attention` (SUB-NEED, account level, `org_id` null) to the owner of a subscription whose measuring device reports a new `blocker` in `quota.need` – only a person can go on (a check for humans, a login in the subscription's own way, a mailbox) – `ref` = `<blocker>:<subscription record ID>:<cause>`, not again while the same one is unread;
the web client opens the subscription's login with one click.
`message.direct` (ADR-1050) to the recipient person of a new direct message, in the storing transaction, `ref` = `<sender>:<message>`; `rotation.required` is no longer created (KOR-34, ADR-058: owed rotations run silently in the admins' browsers); existing rows stay valid and render neutrally.

Notifications of work management **(new, ADR-906 §9, work package WM-16a; feature `work_management`, §4.6)**.
Each
kind tells of a task, to people who read it; every row names its task, and its target is that task (`{kind:
task}`).
The `ref` of the four kinds of WM-16a is `<by>:<what>`: `<by>` the person who made the change, empty when no person did
(the hub itself, an agent's session, a rule), which `detail.by` gives as null.

- Kind: `task.assigned`
  - To: the person a task was assigned to, at its creation or by a change of its person
  - `ref`: `<by>:`
  - `detail`: `{by}`
  - Preference key: `assigned`
- Kind: `task.status`
  - To: the watchers of the task: a field that holds a status changed (`status`, or `status_id`, the own status in the workflow of the task's topic, also within one category), the hub moved the status on a prompt (todo or completed to inProgress), or the task was closed by whomever
  - `ref`: `<by>:<fields>`
  - `detail`: `{by, fields}`
  - Preference key: `status`
- Kind: `task.changed`
  - To: the watchers: another registered field changed (urgency, person, topic, resolution)
  - `ref`: `<by>:<fields>`
  - `detail`: `{by, fields}`
  - Preference key: `changed`
- Kind: `task.mentioned`
  - To: a person named as mentioned in a text of the task (`POST /v1/tasks/{task}/mentions`)
  - `ref`: `<by>:<event>`
  - `detail`: `{by, event}`
  - Preference key: `mentioned`
- Kind: `task.due` (WM-09, ADR-906 §9)
  - To: the person the task is assigned to, on its due day - the UTC day of the job `dates.due` (§4.6.13), once per task and due day
  - `ref`: `<day>`, the due day `YYYY-MM-DD` (no `<by>`: no person acts)
  - `detail`: `{day}`
  - Preference key: `due`
- Kind: `sprint.state` (WM-07, §4.6.14)
  - To: the assignees of a sprint's tasks when the sprint is started or completed (for a completion: of the tasks it holds and of those the completion moved out); one row per assignee, about the first of that person's tasks in the sprint by rank that the person reads - so nobody hears of a sprint none of whose tasks they read
  - `ref`: `<by>:<started|completed>:<sprint>`
  - `detail`: `{by, state, sprint_id}`
  - Preference key: `sprint`
- Kind: `task.agent_offer` (WM-14, §4.6.15)
  - To: the person who may start an agent on the task a rule offered it for: its assignee where that person may write the task, else its owner
  - `ref`: `<rule>:<offer>`
  - `detail`: `{rule_id, offer_id}`
  - Preference key: `offer`
- Kind: `automation.notice` (WM-14, §4.6.15)
  - To: whom a rule's action `notify` names - the assignee, the reporter, the watchers, the person of the trigger or one person - who reads the task
  - `ref`: `<rule>:<run>`
  - `detail`: `{rule_id, run_id}`
  - Preference key: `rule`

`<fields>` are the names of the changed task fields of `PUT /v1/tasks/{task}/fields` – codes of the hub, at most 32,
separated by commas, in the order of the field registry –, never a value; a close names `status`.
Which field tells
the watchers, and with which of the two kinds, is part of the field registry (`TaskField.notifies`, `notify_kind` of
`agent_hub.tasks.fields`), so a package that adds a field decides it with the field.
The rules, the same for every
kind (`agent_hub.notifications.work`):

1. never the acting person (the person of the request; a change no person made leaves nobody out);
2. only a recipient who reads the task at that moment as an active member with access to its workgroup (ADR-906 §12,
   invariant 2) – a watcher or assignee who does not gets nothing, and a support person is never a recipient;
3. not a recipient who switched the kind's preference off (`work_notifications`, §4.1);
4. `task.status` and `task.changed` not while the recipient has an unread row of the same kind about the task (a task
   that changes often rings once until it is read);
5. one write tells a person once: the new assignee gets `task.assigned` and not also the watchers' row, and the
   watchers get one row per write – `task.status` when a changed field names that kind, else `task.changed`, with
   every changed field;
6. nobody is told twice beside the existing kinds: a person a write makes the one the task waits for
   (`task.attention` with the reason `assigned`, ADR-351) is told by that kind alone; the owner and the assignee of a
   task assigned to another person hear of its close by `task.reply` and get no `task.status` for it; a person a
   whiteboard entry already reached as `whiteboard.entry` or `task.reply` is not told `task.mentioned` for a mention
   in that entry; an edit of an entry (`whiteboard.edit`) tells a person it newly mentions once, and not one an
   earlier event of the same entry mentioned already; a task captured with `person.request` tells its person by
   `task.attention` alone; a write that closes a task, by whichever field, tells of the close and not of an
   assignment or another change in the same write.

A status change that is refused (`409 conflict` with `transition` or `condition`, a `400`) or changes nothing tells
nobody.
The moves of a status that goes or of a topic given another workflow ("A status that goes" above: the
request's share and the job `workflows.moves`) tell no watcher: they are an administrative repoint of up to 2000 tasks per step,
audited per task, not a status change of a person.

Rows written inside a request are published after its commit (`notification` frames with the recipient's unread
count, as every other kind); the close of a task tells its watchers after the commit of the close, whichever route,
job or agent closed it.
None of these kinds is pushed to installed apps.
A later package adds a kind of its own
data through the same mechanism: an entry of `agent_hub/<area>/notification_kinds.py` with its preference key and the
split of its `ref`, and a call of `agent_hub.notifications.work.notify` with the recipients its data names
([ADR-906](../adr/906-work-management.md) §9, "Built by WM-16a").
While the feature is off no row of these kinds is
written; rows stored before stay listed with their `detail`.

Push notifications (installable web app, extends ADR-020): after the commit, every published row of the kinds
`task.idle`, `task.failed`, `task.attention` (categories `needs_decision` and `blocked`), `task.reply` and
`message.direct` (ADR-1050; variant `message`, `url` `/notifications`, neither sender nor text) is also sent
to each push subscription of its recipient (`agent_hub.push.sender`), as standard Web Push: payload encrypted for the
browser (RFC 8291, `aes128gcm`), VAPID authorization with the hub's push key (RFC 8292), `TTL` one day, `Urgency` high
for a task that waits for its person, failed or is blocked.
The payload holds no content: `{v, kind, variant, url, tag,
notification_id, lang, unread}` – `variant` one of `done`, `failed`, `answer`, `decision`, `assigned`, `blocked`,
`reply`, `message`, which the service worker turns into a fixed sentence in `lang`; `url` the in-app path `/o/<org>/t/<task>`
(else `/notifications`); `tag` `<kind>:<task>`; `unread` the recipient's unread count (app badge).
The kind `host.waiting` (ADR-904 stage S4b) is pushed the same way as the variant `laptop`, with `Urgency` high: a session waits for the owner's laptop.
The kind `model.access_none` (to the organization's admins, once per outage) is pushed the same way as the variant `no_access`, with the `url` `/notifications`.
A push service that
answers 404 or 410 no longer knows the subscription: it is deleted (its row stays in `row_history` with the endpoint
only as `endpoint_sha256` and without its keys, E-66).
Other failures are logged with the subscription ID
and status only and not retried; the notification stays in the app.

### 4.10 Device requests

- Endpoint: `POST /v1/device-requests`
  - Right: user (device must be in `GET /v1/me/devices`)
  - Request → Response: `{envelope,org_id?,slot?}` (`04-crypto.md` §4.5) → `{request_id,state}`; `header.user` = the user or the user's own-identity agent (signed with its key; the request belongs to the user; follow-ups compare through the user; the device's response names the requester, ADR-082);
    `org_id` (KOR-47): a `github.connect` for a company account of that organization, only by its active admins (`403 forbidden` otherwise, or for another kind);
    `slot` (KOR-73, ADR-100 §2): the root's subject (for `claude.login` the subscription record it fills) – an active root is replaced only by a new root of the same user, device, kind and slot (no slot is a slot of its own), so logins of different subscriptions run side by side;
    the one exception is `telegram.link` (ADR-706 §3): one open request per user on any device - its slot is the user, so a new link replaces an open one also on another device,
    and it goes only to the device of the newest main session of the user's hosted orchestrator (`403 device_not_assigned` otherwise) whose runner announced the feature `telegram` (`409 peer_outdated` with `detail.devices` otherwise)
- Endpoint: `GET /v1/device-requests/{id}`
  - Right: user (owner)
  - Request → Response: → state + responses, and `picture {frame, envelope}` or null: the newest relayed picture of a check for humans of an active `claude.login`, from its arrival until the response after its own `verify`, the request's end or its expiry; else null (ADR-100 amendment of 2026-12-12; never a stored response)
  - `org_id`: the organization the request names (a company account, or ADR-1892 the organization's subscription of a `claude.login`, `mailbox.check` or `vnc.open`), null for the user's own; a client follows such a request, sends its follow-ups and opens its screen with the device of the organization's key
- ADR-1892 (switch `org_subscriptions`): an active admin's `claude.login`, `mailbox.check` and `vnc.open` of an organization's subscription name the organization (`org_id`, and `owner` in the sealed body, also in every follow-up).
  They go to, are delivered to and stay with a device that holds the organization's key while the sender is an active admin (`store.serves`), and the device end of such a `vnc.open` tunnel is admitted by the same rule.
- Endpoint: `GET /v1/vnc/{request}` (WebSocket)
  - Right: user (owner) of an active `vnc.open` root signed with the user's own identity (never an agent's), connecting with a key that acts with that identity (a browser session or an agent that signs with its user's identity; never an agent with its own identity)
  - Request → Response: the client's end of a VNC tunnel (ADR-106 §3): `{"type":"paired"}` once the device joined, then binary records relayed unchanged (end to end encrypted, at most 16 400 bytes each); refused before anything is relayed otherwise
- Endpoint: `GET /v1/sessions/{session}/terminal/{request}` (WebSocket)
  - Right: task:read on the session's task, the user of an active `terminal.attach` root (signed by the user or the user's agent, E-49)
  - Request → Response: the person's end of a terminal tunnel (ADR-544): `{"type":"paired","session","access"}` once the device joined - `access` `write` for `task:write` (a support `write` release included), else `read` -, then binary records relayed unchanged (one SSH connection inside the records of ADR-106);
    refused before anything is relayed for another user's request, a session that is unknown, ended or on another device, or a task the user may not read

A `vnc.open` (ADR-106) asks the device for a VNC connection to a screen that waits for a person; its tunnel joins the
client's `GET /v1/vnc/{request}` and the device's `GET /v1/device/vnc/{request}` (§6.1) in the hub process's memory
for at most the request's expiry, with the audit rows `vnc.connect` and `vnc.close {reason, seconds, bytes}`.

A `terminal.attach {session, window, public_key}` (ADR-544, KONZEPT E-56; slot = the window) asks the session's
device for the person's terminal on the session's tmux pane; its tunnel joins the person's
`GET /v1/sessions/{session}/terminal/{request}` and the device's `GET /v1/device/terminal/{request}` (§6.1) the same
way, with the audit rows `terminal.connect {session_id, access}` and `terminal.close {reason, seconds, bytes}`.
It
carries one SSH connection from the person's `ssh` to an `sshd` the device starts in the session's VM for it; the hub
decides the access, the device attaches read-only for `read`.
Every session of a task can be attached, a subagent's
as well as the main session (KONZEPT E-56, change of 2026-12-04): the rights are its task's. The hub checks the person's right again every minute while the tunnel is
open and closes it when the right or the access changed, or when the check itself fails.
Such a request expires after
12 hours (a window connects again by itself).
A file the person drags or pastes into the window is uploaded as a
prompt attachment of the task's workgroup (§4.6, `task:write`) and named in a follow-up `{session, files}` of the
window's open request; the device puts it into the session's workspace for a `write` connection and answers
`{step:"files", paths}` without `final`, so the chain and its tunnel stay (ADR-544 section "Files into the window").

A `telegram.link {code_hash}` (ADR-706; credential kind `telegram_bot`, one open request per user) asks the device of
the newest main session of the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`, also when closed) to link one Telegram account to the user's bot: `code_hash =
b64u(SHA-256("telegram-link\0" ‖ code))` of a code of 8 Crockford base-32 characters that the browser drew and shows
with the deep link `https://t.me/<bot>?start=<code>`; the code itself is never sent.
The device compares the hash of the
code of a `/start <code>` in a private chat of the bot in constant time, writes the record's next version with the
account added (`PUT /v1/device/credentials/{owner}/telegram_bot` with the `request_id`) and answers with `final`; the
expiry ends it (`timeout`), a user without a `telegram_bot` record gets `failed` `credential_missing` at once, and an
answered request never links again.
Wrong codes are counted per Telegram account: an account's
fifth wrong code bars that account from the request and never ends it, so a stranger cannot end the user's link.
The
user's own agent sends the same request (`agent-platform telegram link`), and since ADR-1528 so does the hosted
orchestrator's agent for its user, signing the envelope as itself: the request is stored as the user's, in the user's
slot.
Such a request expires after 10 minutes.
Its one follow-up is
`{cancel: true}` (the web's "Close" while the request is open): the device drops the open link, so the code links
nothing any more, and answers the request `failed` `timeout` with `final` (the code expired early; the closed list of
failure codes has no closer one); any other follow-up body is ignored.
The hub stores the request only for a device
whose runner announced the feature `telegram` (`Agent-Features`, §6.2); for any other it answers `409 peer_outdated`
with `detail.devices` naming that device (an older runner answers the kind `failed` `upstream_error` at once).

A `program.login {kind: "openai_subscription"}` (the owner decision of 2026-12-14, ADR-1027 §3 amendment) is the
subscription login of the second agent program, routed like `claude.login`: to the device the client chose for the
purpose `program_login` (a central executor that serves it where one exists, else a runner device that serves it).
The hub stores it only for a device whose runner announced `login.program` (§4.1; `409 peer_outdated` with
`detail.devices` naming the device otherwise, a central executor included).
The device answers `authorize {url, user_code?}` and, once it stored the owner's `openai_subscription` record under
`CK` (`PUT /v1/device/credentials/{owner}/openai_subscription` with the `request_id`), `done` with `final`; no response
carries a token.
It is a request kind of its own so that the hub sees in the signed header which login it routes.
While the switch `org_subscriptions` is on, an active admin's `program.login` may name an organization (ADR-1882 as
amended on 2026-12-21 and 2026-12-23, ADR-1892): `owner` in the sealed body and `org_id` in plaintext; it goes to a
device that holds the organization's credential key, as `claude.login` of the organization (`store.org_device`; `403
device_not_assigned` for any other device), which stores the login as the organization's `openai_subscription` record
under that key (`PUT /v1/device/credentials/{org}/openai_subscription` with the `request_id`).
A `model.check {kind}` and a `model.login {kind}` (ADR-1027 §3) go to a valid central executor only (`403
device_not_assigned` for any other device, `409 conflict` `central_unavailable` without one); a `model.login` is the
login of the held family and is refused at its creation with `409 combination_unavailable` and `detail.reason`
`owner_decision_open` until the owner decides (ADR-1027 §12 b and c), whatever kind its sealed body names - nothing is
stored.

If `GET /v1/me/devices` is empty (fresh private org), the web client first runs the device auto-assign batch of
§4.6.1 step 1 for the user's default workgroup, then sends the request.
The hub sets the request `answered` when
a response with header `final:true` arrives (success or error – the outcome is inside the ciphertext);
`expired` after 15 min without a final response (12 hours for `terminal.attach`, 10 minutes for `telegram.link`).
Follow-up requests
(`follows` set) are accepted only while the original is `pending` or `delivered`.

### 4.11 Monitoring and audit

- Endpoint: `GET /v1/monitoring/overview`
  - Right: org:member
  - Request → Response:
    `?org=` →
    `{devices:[{device_id,online,capacity,capacity_low,capacity_reasons,memory_use,load,session_limit,latest}],vms:[{vm_id,device_id,wg_id,state,latest,cpu_state}] (only own wgs),sessions:[{session_id,task_id,wg_id,state,vm_id,latest,usage,context_share}] (wg:read),workvms:[{workvm_id,device_id,session_id,task_id,wg_id,state,latest,cpu_state}] (the work VMs of those
    sessions),sessions_total,truncated,devices_truncated,summary:{capacity_low,memory_alarms,unassigned}}`; at most 2 000 sessions, the most recently active first; the devices of the org's device list (cap 10 000, `devices_truncated` when cut);
    every sample (`latest`, also in the SSE `metrics` frames) carries `net_rx_rate`/`net_tx_rate`, the bytes per second since the entity's sample before (null without one or after a counter reset;
    computed on read, so older samples have them too), `mem_share`/`disk_share`/`guest_mem_available_share` (used over present, null without both, without a positive present value or when the used value exceeds it, `agent_hub.monitoring.read.share`) and `stale_at` (60 s after `ts`: a client greys the sample once its clock is past it);
    `context_share` is the share of the context window the session's newest request used (null without usage or a window, `agent_hub.consumption.totals.context_share`); `vm_id` is the VM the session row names;
    `summary` counts, over every entity the member sees and before the session cap, the devices with `capacity_low`, the VMs and work VMs whose fresh memory sample raised an alarm, and the entries assigned to no listed device or VM (`agent_hub.monitoring.read`); `cpu_state` (CPU-HEALTH: `ok`, `tight`, `full` or null) as in 08-monitoring.md §6;
    the devices a platform operator retired (`retired` of the org's device list, ADR-1006) are left out
  - Monitoring scope: `summary.memory_alarms` (here and in `GET /v1/platform/fleet`) counts VMs and is no figure of a device, and every device figure is a value of its physical host only (08-monitoring.md §1.2).
- Endpoint: `GET /v1/monitoring/series`
  - Right: as overview for the entity
  - Request → Response: `?entity_kind=&entity_id=&metric=` and either `&range=` (`15m`, `1h`, `6h`, `24h`, `7d`, `30d`, `90d`: the hub answers the window of the range that ends with the bucket holding its clock, `agent_hub.monitoring.read.RANGES`) or `&from=&to=&step=` (`step` ≥ 15 s raw within 7 h, ≥ 300 s from rollups) → `{points:[[ts,value]],from,to,step,rollup}`;
    besides the stored metrics the rates `net_rx_rate`/`net_tx_rate` (bytes per second between a bucket's newest counter value and the one of the bucket with a value before it; null for the first one and after a reset), the CPU health and the memory inside a VM (CPU-HEALTH, 08-monitoring.md §1.1)
- Endpoint: `GET /v1/monitoring/job` **(JOB-TIMELINE)**
  - Right: org:member, wg:read of the job's session
  - Request → Response:
    `?id=` a job (`j-…`) or test run (`tr-…`) → `{job_id,run_id,workvm_id,session_id,task_id,wg_id,started_at,ended_at,interval_ms,step_ms,peak_bytes,oom_kills,oom_killed,samples:[[offset_ms,job_bytes,available_bytes,psi_some_avg10,psi_full_avg10,job_cpu_usec]],cores,summary:{points,missing,max_job_bytes,min_available_bytes,max_psi_some_avg10,max_job_cores,peak_bytes,oom_killed}}` (pressures in
    percent 0..100; `samples` ordered by offset, `cores` per point and `summary` computed by the hub, E-58): the memory and CPU timeline of one ended job of a work VM (08-monitoring.md §4.1); unknown or invisible `404`
- Endpoint: `GET /v1/monitoring/capacity` **(feature `device_capacity_charts`)**
  - Right: org:member
  - Request → Response:
    `?org=&range=` (`range` one of `1h`, `5h`, `24h`, `7d`, `30d`, `90d`) →
    `{from,to,step,rollup,points:[[ts,free_percent|null]],available:[[ts,count]],devices:[{device_id,name_hint?,cpus|null,points:[[ts,free_percent|null]]}],devices_truncated,device_points}`: the free device capacity of the organization over time (08-monitoring.md §6.3).
    `points` holds one entry per step of the window `[from, to)`, `ts` the step's start; `free_percent` (0..100) is the average of the device-free values of the devices available in the step, each weighted by its CPU cores (sum(cpus x free) / sum(cpus)), null for a gap; it is measured headroom, not schedulable capacity.
    `available` holds the number of devices available in each step (0 where none was), `devices` each device that was a device of the organization in the window with its own device-free value per step (null where it was not available or had no figure), in the order of the device list.
    A device counts only in the steps that lie wholly within one of its memberships and start before it was retired (08-monitoring.md §6.3).
    `device_points` false when more devices are listed than the chart draws lines for (3, `agent_hub.monitoring.capacity.DEVICE_LINES`): then every device's `points` is empty, so the answer holds at most 3 devices times the window's steps of device points.
    `step` in seconds (300, 1800, 7200 or 21600), `rollup` true when the window was read from the 5-minute rollups.
    `400 request_invalid` with the pointer `/org` or `/range` for a missing or malformed value; `404 not_found` for an unknown organization or one the caller is no member of; read log `read.monitoring.capacity`.
- Endpoint: `GET /v1/monitoring/runner-usage` **(feature `device_capacity_charts`)**
  - Right: org:member; only sessions of workgroups with wg:read count
  - Request → Response:
    `?org=&range=` (the ranges of `GET /v1/monitoring/capacity`) →
    `{from,to,step,rollup,pending:{from,to}|null,people:[{user_id,core_seconds,measured_seconds,session_core_seconds|null,workvm_core_seconds|null,sessions,workvms,mean_cores,share}],total:{people,core_seconds|null,measured_seconds,sessions,workvms,mean_cores|null}}`: who used how much runner capacity in the window (08-monitoring.md §6.3).
    `pending` is the span of the window the hub's rollup pass has not reached and that lies before the newest hour up to the hub's clock (a window of `30d` or `90d` ends hours after the clock): still being computed, its use is in no figure of the answer; null when every part of the window is counted.
    `core_seconds` is the measured CPU in core-seconds of the person's sessions and work VMs, `measured_seconds` the seconds their CPU samples cover, `session_core_seconds`/`workvm_core_seconds` the two parts (null where that kind measured nothing), `sessions`/`workvms` how many of them measured CPU in the window.
    `mean_cores` is `core_seconds` over the window's length in seconds, `share` the person's `core_seconds` over the total's (0 when the total is 0).
    People by `core_seconds` (descending), then `user_id`; only persons with a measured CPU value; `total.core_seconds` and `total.mean_cores` null when nothing was measured.
    Numbers and IDs only: the clients name the people by the organization's member list.
    Errors as for `GET /v1/monitoring/capacity`; read log `read.monitoring.runner_usage`.
- While the hub switch `device_capacity_charts` (`src/agent_hub/features.json`) is off, both routes do not exist and answer like any unknown path; the clients read the switch in `features` of `GET /v1/config`.
- Endpoint: `GET /v1/monitoring/runner-hours` **(feature `start_device_capacity`, ADR-1291)**
  - Right: org:member; only sessions of workgroups with wg:read count
  - Request → Response:
    `?org=&range=` (the ranges of `GET /v1/monitoring/capacity`) →
    `{since,until,complete_from|null,total|null,hours:[{start,core_seconds|null}],people:[{user_id,total,core_seconds:[…]}],people_count,people_rest:{count,total,core_seconds:[…]}|null,kinds:[{kind,total|null,core_seconds:[…]}]}`: the used device capacity per UTC hour (08-monitoring.md §6.3a).
    `hours` holds every UTC hour from the one holding the window's start (`since`) to the one holding its end (`until`), oldest first; each line holds one value per hour in that order.
    `kinds` is always `session`, `workvm`, `ci` in this order; `people` every person with use while there are at most four, else the three who used most, with `people_rest` the sum of the others (null else) and `people_count` the number of people; people by total (descending), then `user_id`.
    Every figure is in core-seconds, null for an hour before `complete_from` (from where the hub's hours are complete; null while none is) and for an hour not begun by the hub clock (the end of a `30d` or `90d` window); `total` null while no hour is complete.
    Errors as for `GET /v1/monitoring/capacity`; read log `read.monitoring.runner_hours`.
- While the hub switch `start_device_capacity` is off, the route does not exist and answers like any unknown path.
- Endpoint: `GET /v1/orgs/{org}/audit`
  - Right: org:admin (all), org:member (rows of wgs with wg:read and own actions)
  - Request → Response: `?before=&action=&actor=&task=&session=&wg=&on_behalf_of=&target=&from=&to=` → audit rows newest first; `actor` may name a session; `from`/`to` (header times, each optional) is the time window, applied by the hub: rows at or after `from` and at or before `to`, both inclusive to the millisecond a row's `at` is shown with (rule E-58;
    a malformed one `400 request_invalid` with its pointer; `from` after `to` an empty page; indexes of migration `0084_audit_time_window`);
    `target` (printable ASCII, 1 to 128 characters, only while the switch `merge_requests` is on, ADR-1660 amendment of 2026-12-18) keeps the rows whose `target_id` equals it (the indexes of migration `20261218203702_audit_target_action`);
    with `target` a request reads at most 250 of the target's newest rows, so a page may hold fewer rows than `limit`, even none, with `next_before` set where the next page goes on (`next_before` null is still the end);
    rows of a main agent or subagent (`actor_kind` `main_agent`/`subagent`, KOR-52, ADR-095 §4) carry `on_behalf_of` when known, and the response adds `actors` {session ID → `{task_id,number,agent_path,parent_session_id,handle,main_handle}`} for them (outside the hashed rows; `handle` `#<number>` or `#<number>.<agent_path>` and `main_handle` `#<number>` computed by the hub, rule E-58)
- Endpoint: `GET /v1/me/audit`
  - Right: user
  - Request → Response: `?before=&limit=&from=&to=` → the caller's account audit (KOR-24) in the same form and paging, without `actors`; `from`/`to` as for the org audit

**Rows no list answers.**
Neither list - nor the device's audit read of a workgroup for a process analysis (§6.1) - answers the rows `task.rank`
with `cause` `spread`: the one spread row of each move request of the hub-internal rank (§4.6.12,
`agent_hub.audit.query.HIDDEN`), whose `shifted` depends on tasks the reader may not read (ADR-906 §12, invariant 2).
The row is kept like every other (invariant 5): in the chain, in `…/audit/verify` and in the export.
The hub job behind `…/audit/verify` verifies the whole chain, this row included (a client receives no hash field and verifies no chain of its own).
Rows that no list answers exist already: a row without an organization whose actor is the hub or a device
(`invite.release`, `relay_grant.put`) reaches neither list.
`seq` is the row's place in the hub's one chain, and one request's rows stand together in it (the audit lock is held
to the commit): a move request writes one spread row always, after its other rows, so the distance of two `seq` a
reader sees of one request never depends on a spread; between two requests it counts every row the hub wrote - of
other organizations, of workgroups the reader cannot read (a `task.create` there) -, the chain's numbering for every
row a reader does not see.
- Endpoint: `GET /v1/orgs/{org}/audit/verify`
  - Right: org:admin
  - Request → Response: → `{ok,state,head:{seq,hash},checkpoint,verified:{seq,hash,at},unverified,broken_seq,swept}`
  - Also in the response since ADR-063 §6: `proof` and `anchor` (see the notes below).
  - Also in the response since the ADR-063 §3 amendment of 2026-12-18: `reads_waiting {waiting, more, oldest_at}`, the first rows of reads that are committed in `hub.audit_read_wait` but not yet in the chain (`agent_hub.audit.readwait.status`); they are no part of `head`, `unverified` or `state` until appended.
    Since the amendment of 2026-12-19 the count includes the read log's `audit.repeat` rows that wait there.
    Since ADR-1191 V51 it also includes the waiting audit rows of `PUT /v1/orgs/{org}/pull-overview` (its `org.pull_overview` and its write log's `request.write` and `request.refused`), the one write route whose rows wait there.
    `waiting` is counted up to 10,000 (`readwait.STATUS_LIMIT`) and `more` is true when more wait, so the statement reads at most 10,001 waiting rows however many wait; `oldest_at` is the `at` of the oldest of them: a read's time, or for a repeat row the end of its window.
    Like `head`, `reads_waiting` covers the whole chain of the hub, the reads of every organization: a count and a time, no row and no organization of another.
  - Notes: the answer reads what the hub job `audit.verify` verified and stored (`hub.audit_verify`, ADR-1191 §4, `agent_hub.audit.verification`) and recomputes no hash, so it holds 100 ms at any length of the chain.
    The job verifies the rows after the last verified one in steps of at most 500 rows (`verified`: the last verified row and the time of the job's newest step, `{seq: 0, hash: "0" * 64, at: null}` before its first step), and again every row from `seq` 1 at most once a day (`swept`: `{started_at,seq}` of the newest complete sweep, or null).
    `unverified` is the number of rows of `head` after `verified`; `broken_seq` the first row the job found that does not verify, or null.
    `ok` is true when no such row was found and the newest checkpoint holds (its signature and the stored hash at its `seq`), or none exists yet.
    `state` is the hub's one statement about the chain, which a client shows as it comes: `broken_row` when a row was found that does not verify (`broken_seq`), `broken` when the checkpoint does not hold, `pending` while `unverified` is above 0, `intact` otherwise.
    The operator's `agent-hub audit verify` recomputes the whole chain itself (`agent_hub.audit.query.verify`).
    `proof` is `full`, or `from_anchor` with the signed `anchor` of ADR-063 §6 (`hub.audit_anchor`, null without one): the job verifies the chain from the anchor on without a gap, and before it the chain is provable only up to the anchor (the operator's command checks the rows the anchor sealed).
    With an anchor, `ok` also needs the anchor's signature under the hub key; an anchor whose signature does not verify makes `state` `broken`, and a newest checkpoint whose row the anchor's removal took holds by its signature alone.
- Endpoint: `POST /v1/telemetry/ui`
  - Right: anon
  - Request → Response: `{version,views:{<view type>:{count,blocked_ms,max_bucket}}}` (≤ 64 views, body ≤ 8 KiB; view types `contracts/enums/ui-views.json`, an unknown one counts as `other`; values clamped) → `{}`; anonymous UI health report, stored only as daily counters per version and view type (`08-monitoring.md` §6.1, ADR-086 §5)
- Endpoint: `GET /v1/platform/ui-health`
  - Right: platform:inviter
  - Request → Response: `?days=` (1–90, default 7) → `{from,rows:[{day,version,view,reports,count,blocked_ms,max_bucket}]}` newest day first, at most 10 000 rows (`truncated`)
- Endpoint: `GET /v1/platform/fleet`
  - Right: platform:admin
  - Request → Response:
    →
    `{devices:[{device_id,kind,state,owner_org,org_ids,org_ids_truncated?,online,last_seen_at,agent_version,pause,capacity,capacity_low,capacity_reasons,memory_use,load,session_limit,name_hint?,latest,stale,cpu_share,group_counts,active:{sessions,vms}}],vms:[{vm_id,device_id,kind,state,broken,size:{cpus,memory_bytes,disk_bytes},org_id,wg_id,sessions,session_id,latest,stale,memory_share,group}],orgs:[{org_id,private,owner_id}],summary:{devices,online,paused,vms,memory_alarms,active_vms,active_sessions},hardware_total:{devices,cpus,cpus_devices,memory_total_mib,memory_devices},hub_starts?,devices_truncated?,vms_truncated?,orgs_truncated?}`
    (`group` of a VM: `broken`, `stopped` for a stopping or stopped one, else its kind; `group_counts` the device's listed VMs per group; `cpu_share` the `cpu_ratio` of the device's newest sample over its CPUs and a VM's `memory_share` the `mem_used_bytes` of its newest sample over its `size.memory_bytes`, each null without both or above 100 % (`agent_hub.monitoring.read.share`);
    every sample with the figures of `GET /v1/monitoring/overview`; `summary` counted over the whole platform before any cap; `agent_hub.platform.fleet`):
    every device that is not removed - a retired device is removed, ADR-1006 - (platform and org devices of every org, newest enrolment first, at most 10 000), the VMs of these devices (`kind` `agent` = workgroup VM, `pool` = reserve without a workgroup, `work` = work VM sampled within 15 min;
    `ci` = such a work VM the hub knows as a CI VM of 16-ci-runners.md (`hub.ci_vm`, or a `runtime` item of `vm_kind` `ci`), never listed or counted as `work` as well;
    `broken` = set aside after a failed restart, its newest sample carries the state `broken`; `sessions` = occupying sessions, null for a work VM, whose session is `session_id`; at most 10 000) and the orgs they name (`owner_id`: the founder of a private org, else null; at most 30 000 in the answer's order, `orgs_truncated`; per device at most 100 `org_ids`, `org_ids_truncated`).
    The central executor's host, a VM on the hub host, is in no list and no total of the answer: a device whose runner announced `host.central_executor`, or that a stored central certificate names (the owner's words of 2026-12-21: "in der geräteliste hat eine vm nichts verloren").
    The inventory and the work are apart: `group_counts` and `summary.vms` count every listed VM, also pool, stopped and set-aside ones; `summary.groups` counts the VMs of the whole platform per group, each VM in exactly one group, so they add up to `summary.vms`.
    A VM is active when its newest sample is fresh (60 s), it is neither `broken` nor stopping or stopped, and it is an agent VM with an occupying session or a work or CI VM whose sample is `running` (`agent_hub.platform.fleet.is_active`).
    A device's `active` counts the occupying sessions of its active agent VMs (`sessions`) and its active VMs (`vms`) over its listed VMs; `summary.active_sessions` and `summary.active_vms` count the same over the whole platform before any cap.
    `summary.paused` counts the devices whose `pause` is set, online or not.
    `hardware_total` sums the hardware of the listed devices, after the cap (`agent_hub.platform.fleet.hardware_total`): `devices` the listed devices, `cpus` the logical CPUs (`capacity.cpus`) of the `cpus_devices` that reported a count above zero, `memory_total_mib` the installed RAM (`capacity.memory_total_mib`) of the `memory_devices` that reported it.
    `hardware_total` also sums the disk (contracts/changes/FLEET-HARDWARE.md): `disk_total_bytes`, the volume sizes (`disk_limit_bytes` of the newest sample), and `disk_free_bytes`, the free space, both over the `disk_devices`, the listed devices that are online, whose newest sample is not stale and whose `disk_free_bytes` is not null; an offline device or an old sample adds nothing to them.
    Every device carries `disk_free_bytes`, its newest sample's `disk_limit_bytes` less its `disk_used_bytes`, null exactly when that sample's `disk_share` is null (`agent_hub.platform.fleet.disk_free`).
    A sum of `hardware_total` is null while no listed device reported its figure, and it is never a share.
    `hub_starts` names the hub's own restarts (contracts/changes/FLEET-HUB-STARTS.md, `agent_hub.health.restarts`): `{last_start,starts_1h,starts_24h,unclean_24h,oom_kill}`, counted from the memory of the hub process without a statement, null until the process recorded its start;
    `unclean_24h` counts the starts whose process before ended without its orderly stop, `oom_kill` the kills for memory in the hub's container since its cgroup was created (null where the hub cannot read `memory.events`).
    These counts show what the devices run now; they are not the scheduler's occupancy, which also counts work reserved on a device before it has a VM.
    `pause` of a device: null while it is open for new sessions, else `{at,by,reason}` (since when, which platform operator, the operator's reason; `online` stays the presence, the scheduler counts a closed device as offline, §4.6.2).
    Every read is bounded (ADR-086 §2).
    Operational data only: no name, no task, no title, no text of an organization (names are sealed, `06-web.md` §7.6; the only text is the reason a platform operator wrote for a pause); every read is in the audit (`read.platform.fleet`); `08-monitoring.md` §6.2
- Endpoint: `PUT /v1/platform/devices/{device}/pause`
  - Right: platform:operator
  - Request → Response: `{paused:true,reason}` or `{paused:false}` → `{device_id,changed,pause:{at,by,reason}|null}`: closes the device for new sessions (`reason`: one line of 1-200 characters without control characters and not only spaces U+0020; the agent tool checks the same rule) or opens it again (ADR-075 addendum 11, §4.6.2; `agent_hub.platform.pause`).
    Idempotent: a device closed or open already is left as it is (`changed: false`; a closed one keeps its first time, operator and reason).
    Each change writes an audit row, `device.pause` (empty detail; the reason stays on the device row) or `device.resume {since}` (actor: the operator, target: the device); an opening re-runs the scheduler for the waiting sessions of the device's workgroups.
    `400 request_invalid` (pointer `/reason`) for a reason without `paused: true` or none with it, `403 forbidden` without the platform role `operator`, `404 not_found` for an unknown or removed device.
    Neither stops nor moves anything that runs (no drain; the evacuation is the runbook's, `runbooks/device-certification.md` §5).
    CLI: `agent-platform device pause --device <id> --reason <text>`, `agent-platform device resume --device <id>`
- Endpoint: `PUT /v1/platform/devices/{device}/vm-class`
  - Right: platform:operator
  - Request → Response: `{vm_class}` (`M6` or `M5`) → `{device_id,changed,vm_class}`: the operator's choice of the class of the device (ADR-1085 D15, D16, `contracts/vm/packages.json`; `agent_hub.platform.vm_class`), which wins over the class of its chip.
    M6 is the class sold to every organization (sizes 1, 2, 4, 8 and 12 cores, never handed out twice); M5 marks the operator's own workspace devices, never sold and never charged, handed out several times over as before (sizes 1, 2, 4, 8 and 16 cores).
    Without a choice a device has the class whose `chips` name the chip family of the hardware name its runner reports (`name_hint`, "Mac mini M6" → M6, "Mac Studio M5 Ultra" → M5); a device of a chip no class names has no class and gets no new VM until an operator chooses one (`agent_hub.vm_size.class_sql`).
    The migration `20261214163000_device_class_from_chip` let every existing device whose hardware name names M6 or M5 follow its chip and kept M6 as the choice of every other existing device, so none of them lost its VMs.
    Idempotent: the same choice again writes nothing (`changed: false`); a change writes the audit row `device.vm_class {vm_class,previous}` (`previous` the class the device had, null for none) and re-runs the scheduler for the device's workgroups.
    The class reaches the runner in the device state (§6.1, `vm_class`).
    With it the device state names `default_cpus`, the cores the hub gives a `workvm.request`, a `test.run` or an implicit start that names no size (1 core, null without a class); rule E-84 point 2, owner decision of 2026-12-15 (ADR-1085 addendum).
    It also names `session_vm_order`, by workgroup ID `{order, withheld}`: the hub's decision which running session VMs of the device take a new session and in which order, by its soft target of open sessions per VM (today 12 for 4 cores and 8 GiB) and the VMs' newest samples.
    The hub reads them in one statement for the whole device, and only while the device has a session (`agent_hub.placement.density`).
    The runner takes the VMs of `order` first, passes the `withheld` ones over and keeps its room check for every VM - no limit, no refusal, no VM started for the count alone (ADR-1872, 05-runner.md §3.3.3).
    It also names `test_rule`, the test programs whose `workvm_exec` the runner refuses so that they run in a test VM of `test.run` (null while the switch `tests_in_run_vm` is off; ADR-1594, 13-work-vm.md §12.1a).
    It also names `question_rule` `{reasons}`, the closed list of what only a person can do (`sign_in`, `missing_access`, `reserved_approval`, `order_conflict`): the runner refuses a `human.question`, `human.approval` or `person.request` of a main session whose `reason` the list does not name
    (`question_needs_reason`, §9) and hands the rule with the start of a main session to a guest of the change `WORK-THROUGH`, which refuses `AskUserQuestion` instead of passing it on; null while the switch `work_through` is off, and absent from an older hub, which an older runner reads past (ADR-2194, `contracts/changes/QUESTION-RULE.md`).
    It also names `warm_pool`, whether the device keeps warm reserve VMs - its warm session VM and its warm work VMs - before any demand: the switch `warm_vm_pool`; false, and absent from an older hub, means VMs only on demand (ADR-1824, 05-runner.md §3.2, 13-work-vm.md §7).
    It also names `decisions` (ADR-820, rule E-76, work package WP-00): what a device used to decide from its own settings - `vm_size`, `idle`, `queue`, `pool`, `workvm`, `context`, `log_max_mib`, `browser`, `guest_operator_root` -, stored by the hub per field as the platform default, a default per device kind and an override per device (`hub.device_decision`, `agent_hub.device.decisions`);
    a leaf without a value is left out, and the runner then refuses the work that needs it (`decision_missing <field>`) instead of a default of its own; an older runner reads past it (`contracts/changes/ADR-820-DECISIONS.md`).
    `decisions` also names `default_models` `{opus, sonnet}`, the same for every device: the models the first agent program takes for its own Opus and Sonnet choice, the model catalog's `first_program_defaults` (`agent_hub.models.decisions`, no statement; decisions/CLI-355.md decision 9);
    the runner passes them to every start of that program on `subscription` or `api_key` access (05-runner.md §10.3) and refuses such a start without them (`contracts/changes/CLI-355.md`).
    Since the amendment of decision 9 of 2026-12-23 the catalog names `claude-opus-5-6` and `claude-sonnet-5-5`, and `decisions` also names `model_guest_changes` `{model_id: change}`, the same for every device:
    per model the guest contract change a VM's golden must hold for that program to know the model, the catalog's `requires_guest_change` (the two 5.6 models: `CLI-355-default-models`), computed once from the catalog (no statement), always sent and empty when no model names one;
    the runner passes such a model to no guest without the change - a required model fails the start visibly, a role model as well because the hub binds it with the session's first order, and only an unbound preference is left out - and refuses a start of that program on a credential access without the field (`decision_missing model_guest_changes`).
    A device takes a workgroup only when its stored class offers the workgroup's session VM size (12 cores only M6, 16 only M5), and a device without a class takes none.
    While the hub switch `vm_classes` is on (`src/agent_hub/features.json`, ADR-1085 D12), an M5 device moreover takes work only of the workgroups of the organization that owns it; while it is off, as before the classes, of every workgroup assigned to it.
    Such a device is passed over by the scheduler, and an operator's choice of it is `403 placement_forbidden` (§4.6.2); a platform device of class M5 takes none.
    `400 request_invalid` for another value, `403 forbidden` without the platform role `operator`, `404 not_found` for an unknown or removed device.
- Endpoint: `PUT /v1/platform/decisions` **(ADR-820, WP-00)**
  - Right: platform:operator
  - Request → Response: `{field,value,scope,kind?,device_id?}` → `{field,scope,kind,device_id,value,changed}`: a
    platform operator sets one decision of the devices (a leaf of the device state's `decisions`, for example
    `idle.session_s` or `guest_operator_root`) as the platform default (`scope: "platform"`), the default of one device
    kind (`"kind"` with `kind` `platform` or `org`) or the override of one device (`"device"` with `device_id`);
    `value` null withdraws a kind default or a device override, never the platform default nor the kind default of a
    field that has no platform default (`guest_operator_root`).
    The value has the form of its leaf
    (`agent_hub.device.decisions.LEAVES`); `vm_size.memory_mib` and `vm_size.disk_gib` follow from the cores and the
    class and are never stored.
    The same value again writes nothing (`changed: false`); a change writes the audit row
    `device.decision {field,scope,kind,value,value_sha256}` (a text by its SHA-256) and, for a device, sends it a
    `reconcile` hint.
    A size leaf (`vm_size.cpus`, `workvm.max_size`) takes only a size of the class table (rule E-84):
    for a device override one its class offers (a device without a class: one every class offers), for a platform or
    kind default one every class offers; any other number is `400 vm_size_invalid` with the pointer `/value`.
    A device override is `409 decision_ignored` (pointer `/device_id`; the device lists show its running version)
    while the device's runner is below version 19: such a runner ignores `decisions` and keeps its own former defaults.
    While the minimum runner version is below 19 (it stays 6, ADR-1932; a later release raises it once every device runs
    19), a platform or kind default takes only the former runner default (`agent_hub.device.decisions.FORMER_DEFAULTS`,
    the seeded values): any other value is `409 decision_ignored` with the pointer `/value`, because the runners below 19
    would keep the former one; setting the former default and withdrawing a kind default stay allowed.
    `403 forbidden` without the platform role `operator`, `404 not_found` for an unknown or removed device,
    `400 request_invalid` for anything else.
- Endpoint: `POST /v1/platform/devices/{device}/retire` **(ADR-1006, feature `device_retirement`)**
  - Right: platform:operator
  - Request → Response: `{reason,confirm}` → `{device_id,changed,retired:{at,by,reason},kind,owner_org,owed:{platform_decertify,org_removal:[org_id]}}`: retires a device that will not return, a platform device or a device of any organization (also one the operator is no member of).
    `reason` as for the pause; `confirm` is the path's device ID again.
    The hub, in one transaction: `state = removed` with `retired_at`/`retired_by`/`retire_reason` (the row stays, E-66; final, no route clears it), every live VM row of the device `deleted`, every open device request `failed`, its DFX key revoked, audit `device.retire {kind,state_before,vms,requests,dfx_keys}` (actor: the operator;
    `org_id` the owning org of an org device) and, for every failed request, `device_request.failed {kind,error_code:"device_not_assigned"}` (actor: the hub, as for a device that is no longer eligible; every request transition is audited).
    After the commit the hint `decertified` to the device and the signal `device.retired`, which runs the device-failure sweep at once (§4.6.5: a retired device is failed at once and its sessions end also without another device) and the scheduler for the waiting sessions of its workgroups.
    From the commit on the device is refused (`401 key_revoked`) and in no device list.
    `owed` names what only a key holder can do: `platform_decertify` (a platform device the verified platform log still certifies: the root's `agent-hub platform decertify`, then `agent-hub platform key`) and `org_removal` (an org device still an active member of its org: an admin of that org removes it with the rotation, "Unpair" or `agent-platform member remove`).
    Idempotent: a retired device answers `changed: false` with the stored values and no audit row.
    `400 request_invalid` (pointers `/reason`, `/confirm`; also a `confirm` that is not the path's ID), `403 forbidden` without the role `operator`, `404 not_found` for an unknown device (and while the feature is off), `409 conflict` `{reason: "device_online"}` for an online device.
    CLI: `agent-platform device retire --device <id> --reason <text>`

Usage billing and prepaid credit (KOR-31) are specified in `12-billing.md`: the endpoints `GET /v1/orgs/{org}/billing`
(org:member), `GET /v1/workgroups/{wg}/charges` (wg:read) and `GET /v1/tasks/{task}/charges` (task:read) (section
6; both charge lists `?before=&limit=` optional, §1 Pagination), the `billing` object of `GET /v1/device/state` (section 5) and the outbox item `runtime` (section 4).

`GET /v1/tasks/{task}/consumption` (task:read, read log `read.task.consumption`; [ADR-477](../adr/477-what-every-task-has-consumed.md)):
what the task has consumed → `{task_id, at, measured_at|null, sample_seconds: 15, total: {sessions, workvms, requests,
input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, thinking_tokens, tokens, cache_tokens,
context_share|null, value_micro_usd, value_bases, charged_micro_usd, runtime_ms, workvm_measured_ms, cpu|null,
memory|null}, models: [{model_id|null, …the AI counters, value_micro_usd}], sessions: [{session_id, parent_session_id,
depth, role: main|subagent, state, model_id, created_at, ended_at, runtime_ms, …the AI counters, value_micro_usd,
cost_basis, charged_micro_usd, cpu, memory}], workvms: [{workvm_id, session_id, measured_ms, first_at, last_at, cpu,
memory}], sizes: {standard|large|xlarge: {cpus, memory_mib, disk_gib}}, truncated?}`.
The summary carries the figures
of the chat's usage strip (06-web.md §5.2), computed by the hub: `cache_tokens` (cache read + cache write) and
`context_share` (the share of its context window the last request of the current main session - the newest session
of depth 0 - filled; null without its counter or a known window); `value_bases` are sorted.
They come from the same
hub function as `task_usage` (§4.6: `usage` of `GET /v1/tasks/{task}`, `task_usage` of the `session` frame), which the
strip shows: it never reads this answer.
`sizes` is the capacity
each work VM size reserves (the hub's one table), so a client shows a test run's size without a table of its own.
`cpu`
`{core_seconds, mean_cores, peak_cores, measured_seconds}` and `memory` `{mean_bytes, peak_bytes, gib_hours,
measured_seconds}` are null when never measured.
`value_micro_usd` is the comparison value of the usage counters
(`cost_basis`), never money spent; `charged_micro_usd` the real charges.
The summary covers every session and work VM
of the task, the breakdown at most 1000 rows each (newest first, `truncated: true` when cut).
Unknown, malformed and
foreign tasks answer `404 not_found` alike.
`total` and every session carry `equivalent` (ADR-477 §7): the USD
equivalent at market prices `{total_micro_usd, tokens_micro_usd, resources: [{resource: vcpu|memory|disk|mac|egress,
unit, quantity, amount_micro_usd, unpriced_quantity}], held_ms, unpriced}` - the tokens' comparison value plus the
capacity the session's VMs reserved over the time they were held and the network egress of the session and its work
VMs (in GiB; the buckets not folded yet added live), each part at the market price of its time; a quantity without a
price is named and left out of the total.
A comparison value, never money spent.
The `vcpu` and `memory` quantities of
the task's `equivalent` (vCPU-hours and GiB-hours) are the task's one reserved-capacity figure; no client computes its
own, and the web shows them once, in the equivalent.
Every session of the breakdown also carries `subscriptions`
(ADR-103 §5): the Claude subscriptions that served it, in the form of `GET /v1/sessions/{session}` (section 4.6).

#### 4.11a Market prices

`GET /v1/orgs/{org}/market-prices` (org:admin, read log `read.org.market_prices`; ADR-477 §7): the platform's market
price list of the USD equivalent, the same for every organization → `{currency: "USD", prices: [{price_id, resource:
vcpu|memory|disk|egress|mac, unit, price_usd (exact decimal string), source: {provider, product, region, url},
read_on, valid_from, created_at}], in_force: {vcpu, memory, disk, egress, mac: price_id|null}}`, newest valid-from
first.
The operator adds entries (`agent-hub consumption price add`); `404 not_found` for anyone who is no admin of the
organization.

#### 4.11b Cost monitoring

**(new, [ADR-1010](../adr/1010-cost-monitoring.md); feature `cost_monitoring`, contract change COST-MON.)**
Both
routes exist only while the hub has the feature on (ADR-906 §11); off, their paths answer like unknown paths.
Right
`org:member` (an active member of the organization sees the whole organization's figures, ADR-1010 §5); anyone else,
an unknown or a malformed organization `404 not_found` alike.
Read logs `read.org.costs` and `read.org.costs.person`.
Every figure is summed by the hub in SQL from one snapshot (`REPEATABLE READ`); money in micro-USD (integers), shares
as numbers 0..1 computed by the hub (0 when the whole is 0), times in the header format (§1).

**Period parameters** (both routes):

- Parameter: `period`
  - Values: `today` (default), `7d`, `30d`, `range`
  - Meaning: `today`: from the start of the caller's day in `tz` to now; `7d` / `30d`: now minus 7 / 30 days to now; `range`: `from` to `to`
- Parameter: `from`, `to`
  - Values: header times
  - Meaning: only with `range` (`400 request_invalid` with the pointer otherwise); `to` default now; at most 92 days (`/to`)
- Parameter: `bucket`
  - Values: `hour`, `day`
  - Meaning: default `hour` for `today`, else `day`; `hour` only for a span of at most 7 days (`/bucket`)
- Parameter: `tz`
  - Values: `UTC` or a zone name
  - Meaning: the caller's time zone for `today` and the `day` buckets (`agent_hub.tasks.days.zone_of`); default `UTC`

The orders (the hub orders every list, the clients none; CONTRIBUTING, E-58):

| Parameter | Route | Values (`<key>_desc` or `<key>_asc`) |
|---|---|---|
| `people_sort` | overview (`by_person`) | key `computed` (default `computed_desc`), `real` or `tasks` (the number of tasks) |
| `tasks_sort` | overview (`top_tasks`) | key `computed` (default `computed_desc`), `real` or `number` (the task's number) |
| `models_sort` | overview (`models`) | key `computed` (default `computed_desc`), `real` or `tokens`; `model_id` null always last, ties by the model ID |
| `sort` | person (`tasks`) | as `tasks_sort` |
| `models_sort` | person (`models`) | as `models_sort` of the overview |

Every order goes on by `computed_micro_usd` (descending), `real_micro_usd` (descending) and the ID, so it is total;
another value is `400` with the parameter's pointer.
There is no search parameter: the hub reads no name and no title
(names come from the member list, titles are sealed), so the clients search the rows they hold, as every full list
does (`#q=`, D-796-4).

The hub widens `from` down to the start of its first hour (the hour table's unit) and names the span it summed in
`from` and `to` of the answer.
The span is half open, `[from, to)`: it sums the `cost_hour` rows whose hour starts in
it and the charges whose `at` lies in it.
Both limits (92 days, hour buckets up to 7 days) measure the span as asked,
before the widening; `to` before `from` is `400` (`/to`).
A `day` bucket holds the hours whose start lies in that
calendar day of `tz` (a zone with a half-hour offset shifts its days by that half hour).
`series.buckets` names every
bucket's start, the first at or before `from`; an empty span (`from` = `to`) has the one bucket that holds `from`.
`today` is exactly the caller's day: where its midnight lies inside a UTC hour (a half-hour zone), that hour belongs to
the day before, so `from` is the next whole hour (`to` = `from` until then), and a `day` bucket of today is one bucket.

`GET /v1/orgs/{org}/costs` → the overview:

```text
{ org_id, currency: "USD", at, period, from, to, bucket, time_zone,
  recorded_since|null,            # the first exact hour (the time migration 20261212093011_cost_hour was applied);
                                  # earlier hours are an even spread (ADR-1010 §4); null without that migration row
  egress_through|null,            # the fold cursor: egress after it is not in the figures yet; null before the first fold
  totals: {
    real_micro_usd, computed_micro_usd,
    real:     { tokens_micro_usd, runtime_micro_usd },
    computed: { tokens_micro_usd, vcpu_micro_usd, memory_micro_usd, disk_micro_usd, mac_micro_usd, egress_micro_usd,
                spread_micro_usd },   # the part of computed_micro_usd from back-filled hours
    held_ms, tokens,                  # quantities beside the amounts
    unpriced: [vcpu|memory|disk|mac|egress],
    tasks, people,                    # how many tasks and people have a cost in the span: a real or computed
                                      # amount above 0 (held time or unpriced quantities alone are none; such a
                                      # task is neither counted nor listed, its quantities stay in the totals)
    without_task: { real_micro_usd, charges } },   # charges without a task (ADR-1010 §3)
  by_type: {
    computed: [ { type: tokens|vcpu|memory|disk|mac|egress, amount_micro_usd, share, quantity, unit,
                  unpriced_quantity } ],             # largest amount first; unit as market_price, tokens: "tokens"
    real:     [ { type: tokens|runtime, amount_micro_usd, share, quantity, unit } ] },   # tokens / "hour"
                                                     # both list only the types with a quantity or an amount
  models: [ { model_id|null, tokens, computed_micro_usd, share, real_micro_usd } ],      # by models_sort, null last;
                                                    # at most 1000 (MODELS_MAX)
  models_truncated?,                                # true when the span has more models; absent otherwise
  models_count,                                     # the models with tokens or a charge in the span, before the cut
                                                    # (for "Show all"; also a model whose amounts are 0)
  limits: { people, tasks, models },                # the caps this answer cut at: people 10 (people=all: 10 000),
                                                    # tasks 10 (tasks=all: 1000), models 1000 - no client copies one
  by_person: [ { user_id, real_micro_usd, computed_micro_usd, real_share, computed_share, tasks,
                 computed: { tokens, vcpu, memory, disk, mac, egress },   # micro-USD each
                 real: { tokens, runtime } } ],                           # at most 10 (PEOPLE_OVERVIEW)
  people_more,                                      # how many people the overview left out (the full list: below)
  series: { buckets: [start time, …],               # every bucket of the span, oldest first, gaps as 0
            computed: { tokens: [n…], vcpu: [n…], memory: [n…], disk: [n…], mac: [n…], egress: [n…] },
            real:     { tokens: [n…], runtime: [n…] } },
  top_tasks: [ { task_id, number, wg_id, readable, responsible_id, real_micro_usd, computed_micro_usd } ],   # 10
  tasks_more,
  rates: { market_prices?: [ …the entries of §4.11a in force in the span… ],   # only for an org:admin (below)
           token_bases: [provider|list_price|subscription_equivalent],   # the cost bases of the span's token values
           price_list_versions: [n…] } }                                   # the charges' price list versions
```

`by_person` and `top_tasks` are ordered by `people_sort` and `tasks_sort` (default `computed_micro_usd` descending,
then `real_micro_usd` descending, then the ID); `models` by `models_sort` (default `computed_micro_usd` descending, the
unknown model last).
With `?people=all` the answer carries every person (at most 10 000,
`people_truncated` beyond) for the sub-page "every person"; with `?tasks=all` up to 1000 tasks (`tasks_truncated`).
The shares of a person are over the organization's real and computed totals of the span; `real_share` counts the
charges without a task in the whole.
`rates.market_prices` (the market price list with its sources) keeps the right of
§4.11a: the hub sends it only to an `org:admin` and leaves the field out for every other member (absent, not empty:
an empty list says that no market price was in force); every amount is the same for both.

`GET /v1/orgs/{org}/costs/people/{user}` → one person's tasks, for the drill-down; `user` any user ID (a person without
costs in the span answers zeros, not `404`):

```text
{ org_id, user_id, currency: "USD", at, period, from, to, bucket, time_zone, recorded_since, egress_through,
  totals: { …as above, without people and without_task; tasks: the person's tasks with any cost… },
  by_type: { …as above… }, models: [ …as above, by models_sort… ], models_truncated?, models_count,
  limits: { tasks, models },                   # tasks per page (50) and models (1000)
  series: { …as above… },
  tasks: [ { task_id, number, wg_id, readable, state, status, real_micro_usd, computed_micro_usd,
             computed: { tokens, vcpu, memory, disk, mac, egress }, real: { tokens, runtime },
             held_ms, tokens } ],              # ordered by `sort` (as top_tasks), at most 50 per page
  next }                                       # cursor for `?before=` (null at the end)
```

`next` is an opaque cursor, `<sort value>_<computed_micro_usd>_<real_micro_usd>_<task_id>` of the page's last task
(the sort value: its computed or real amount or its number); the next page, asked with the same `sort`, lists the tasks
after it in that order.
A task of a workgroup the caller does not read has `readable: false` and
no further fields than its ID, number, workgroup and figures (no `state`, no `status`).
Errors: `400 request_invalid`
(pointer of the parameter: `/period`, `/from`, `/to`, `/bucket`, `/tz`, `/people`, `/tasks`, `/people_sort`,
`/tasks_sort`, `/models_sort`, `/sort`, `/before`) for a malformed or contradictory period, a `people`/`tasks` other than `all`, an
unknown order or a malformed cursor - checked first, for anyone, since the form of a request tells nothing of the
organization (only a malformed path ID, of the organization or the user, comes before them: it is `404 not_found`
like an unknown one, whatever the parameters); then `404 not_found` for a caller who is no active member or an
unknown organization, and for both paths while the feature is off.
CLI: `agent-platform costs overview
--org <org> [--period] [--from] [--to] [--bucket] [--tz] [--all-people] [--all-tasks] [--people-sort] [--tasks-sort] [--models-sort]`,
`agent-platform costs person --org <org> --user <user> [same period options] [--sort] [--models-sort] [--before]`; `--from`/`--to`
take any ISO-8601 instant with a zone and are sent in the hub's form (UTC with milliseconds); both end as
`hub_refused` with `reason` `cost_monitoring_off` while the hub has the feature off.

**AI value overview** ([ADR-1164](../adr/1164-ai-value-overview.md); feature `ai_value`, contract change AI-VALUE).
Its three routes exist only while the hub has the feature `ai_value` on; off, their paths answer like unknown paths.

- `GET /v1/orgs/{org}/costs/value` (`org:member`, read log `read.org.costs.value`): the tokens of the organization's tasks in the span valued twice, as the API value (the `value_micro_usd` of the span's `cost_hour` token rows, without work-VM compute) and as the subscription value (the subscription cost of the span x the task's tokens / all tokens of the span).
  It takes the period parameters above, `tasks=all`, `people=all`, and the orders `tasks_sort` (`api`, `subscription`, `tokens`, `number`), `people_sort` (`api`, `subscription`, `tokens`, `tasks`) and `models_sort` (`api`, `subscription`, `tokens`), each `<key>_desc|asc`, default `api_desc`.
- The answer (`contracts/api/org-costs-value.response.json`): the span as above, `totals` (`tokens`, `spread_tokens`, `tasks`, `people`), `api` and `subscription` (value, price per million tokens, the subscription cost and the counted subscriptions), `factor` with `factor_reason`, `tiers` and `unassigned` (the subscription assumptions) and `subscriptions` (only for an `org:admin`).
  `factor_reason` is null when `factor` is a number, else why it is null, the first that applies in this order:
  `no_subscriptions` (no subscription counted in the span), `no_priced_subscription` (none of them has a tier with a price in force in its active time), `subscription_cost_zero` (the priced ones cost 0: a price of 0, or an active time too short for one micro-USD), `no_tokens` (the span has no tokens).
  `api.per_million_micro_usd` and `subscription.per_million_micro_usd` are null only when the span has no tokens.
  It goes on with `series` (tokens and both values per bucket), `tasks`, `people` and `models` with both values, the caps (`limits`, `*_more`, `models_count`, `*_truncated`) and `assumptions` (codes the clients translate).
  Each entry of `subscriptions` also names `owner_id` (the record's owner while an active member of the organization, else null) and `pool` (the operator's pool reaches the organization through the record under the rule below).
  A subscription counts when the one rule of the shared subscriptions (ADR-788 section 1) releases it for the organization, or when it served one of the organization's sessions in the span (ADR-1164 section 3).
  The rule releases a further record whose use mirror names the organization while its owner is an active member of it, or one the operator's pool reaches it through.
  A use mirror that names the organization while its owner is no active member of it adds nothing.
- `GET /v1/orgs/{org}/costs/value/settings` (`org:admin`, read log `read.org.costs.value.settings`): the stored settings, `{org_id, at, prices, assignments}` - the newest price of every tier with a price row and the newest tier of every subscription with an assignment row, each assignment with `owner_id` as above (`contracts/api/org-costs-value-settings.response.json`).
- `PUT /v1/orgs/{org}/costs/value/settings` (`org:admin`, audit `org.ai_value_settings`): the monthly price per subscription tier and the tier of each subscription the organization counts, appended with their history; the answer is the settings after the write and `written`, the rows it added.
  One write takes at most every tier once and 500 assignments (`400 request_invalid` above), so the largest body stays within the 100 ms of ADR-1191.
  An assignment of a subscription the rule does not release for the organization now and that never served one of its sessions is `400 request_invalid` with the entry's pointer.
- Errors as above.
  The settings read follows the read rule of §1: anyone but an active member of the organization, an unknown or a malformed organization `404 not_found` alike, an active member who is no admin `403 forbidden`.
  The settings write follows the write rule of §1: after the form of the body (`400 request_invalid`), a caller who is no admin of a known organization (a member or not) `403 forbidden`, an unknown or malformed organization `404 not_found`.
  CLI: `agent-platform costs value --org <org> [period options] [--all-tasks] [--all-people] [--tasks-sort] [--people-sort] [--models-sort]` and `agent-platform costs value-settings --org <org> [--price <tier>=<usd>|none]... [--tier <subscription>=<tier>|none]...`; both end as `hub_refused` with `reason` `ai_value_off` while the hub has the feature off.

### 4.12 Community

The endpoints of the community (`/v1/community…`), its error codes and the audience `all` with the frame `community` are
specified in `14-community.md` §4 and §5 (KOR-26, ADR-069).
The hub computes the reader's unread count and the actions
of each message there and serves them with the messages, the read position and a deletion; clients compute neither.

### 4.12a Direct messages **(new, ADR-1050)**

Messages between two members of an organization both belong to, end-to-end encrypted (the format: `04-crypto.md`
§4.19).
Every route is signed by a browser session or the user's agent (KOR-24), right `user`, and exists only while
the feature `direct_messages` is on (ADR-906 §11; otherwise `404 not_found`).
The person of a request is its user, the
author of a sent message must be the request's cryptographic actor (the user or its own-identity agent).
The contract,
with every check in its order, is ADR-1050 C4.

- Endpoint: `POST /v1/direct-messages`
  - Right: user
  - Request → Response: `{message: {header, ct, sig}}` → `{id, org, thread, created_at, replayed}`; after the form and the author (the request's actor), a message stored under `header.id` answers first: the same bytes `replayed: true` (also after the members changed), other bytes `409 id_conflict`;
    the sender person and the recipient (`header.to`) are active user members of `header.org` (sender: `403 forbidden`; recipient: `404 not_found`, itself `400 request_invalid`); `header.reply_to` names a message of the same two persons in the org;
    `header.keys` names exactly both persons and their active agents in the hub's verified log (`409 conflict` with `detail {reason: "readers_changed", readers}`); signature under the author's key (`401 signature_invalid`); per person 20, then one every 3 s (`429 rate_limited`; a repeat takes no token); audit `direct_message.send {ct_bytes, reply}`;
    a `message.direct` notification to the recipient and the frame `direct_message` to both persons
- Endpoint: `GET /v1/direct-messages/conversations`
  - Right: user, member of `org`
  - Request → Response: `?org=&before=&limit=` (≤ 100, default 50) → `{org, unread, total, complete, next_before, conversations: [{with, last_id, last_at, unread, messages}]}`, one page newest first; `total` the hub's count of all the caller's conversations in `org`;
    `before` the other person of a listed conversation (`next_before` of the page before, `400 request_invalid` for none of the caller's) starts the page after it; `next_before` null and `complete` true on the last page; the counts are the hub's
- Endpoint: `GET /v1/direct-messages`
  - Right: user, member of `org`
  - Request → Response: `?org=&with=&before=&limit=` → `{org, with, total, unread, next_before, messages: [row]}`, one conversation newest first, `total` the hub's count of all its messages; `row = {id, org, from, author, to, reply_to, thread, created_at, read_at, message}`
- Endpoint: `GET /v1/direct-messages/{id}`
  - Right: user, one of the two persons, member of its org
  - Request → Response: → `{message: row}`; anybody else `404 not_found`
- Endpoint: `PUT /v1/direct-messages/read`
  - Right: user, member of `org`
  - Request → Response: `{org, with, until}` → `{org, with, unread, marked}`: `read_at` on the unread messages from `with` to the caller up to `until`

### 4.13 Rights profiles (KOR-51, ADR-094)

A rights profile is an optional restriction of a session `{name, operations, reads}` (`common.json#/$defs/agent_profile`):
the operation types it may request and the reach of its reads (`task` ⊂ `workgroup` ⊂ `all`).
No profile = every right
(A1, E-11); nothing assigns one by default.
Built-in roles `read_only`, `development`, `security`, `review`, `merge` are
derived from the class of every type (`contracts/ops/classes.json`), and `analysis` (KOR-53, ADR-097 §2: the classes of
`read_only`; an analysis task gets it at creation, and the harness names the analysis brief to a main session with it), and
`orchestrator` (ADR-320 §3, ADR-912: only the read-only lookups of `profiles.model.ORCHESTRATOR_OPERATIONS` - GitHub
reads, `github.checkout`, `browser.open`, `browser.close`, without the right `browser.input` - besides
capturing tasks and managing other sessions through its
agent tool, which calls every route of its user but `agents/scope.ORCHESTRATOR_EXCEPTIONS` (ADR-1528); the hosted orchestrator's task gets it
at creation and keeps it, and no task with it changes or clears it), and `task_orchestrator` (ADR-1012 §2: the classes
`read`, `delegate`, `ask`, `review`, `merge` and of `write` and `run` only `profiles.model.COORDINATION_WRITES`'
coordinating types - never a commit, push, rebase, branch, pull request, test run, work VM, Mac, scan report,
`web.request` or `browser.input`; computed as the innermost snapshot of a main session of a task whose `handling` is
`orchestrator`, never stored, never inherited by its children, never assigned by a person or a `subagent.request`,
`403 forbidden` with `detail.reason: "task_orchestrator"` / `rights_denied`); own profiles belong to an organization or a
workgroup and resolve in the order workgroup, organization, built-in (built-in names are reserved).
Besides operation
types, `operations` may hold a **right** (`contracts/ops/classes.json` `rights`, ADR-912): `browser.input` (class `run`,
valid only next to `browser.open`) is what the browser tools that act in a page need; it is never requested
(`unknown_type`), and the listing names it in `classes` like a type.

- Endpoint: `GET /v1/workgroups/{wg}/agent-profiles`
  - Right: wg:read
  - Purpose: `{profiles:[{name,operations,reads,scope:"builtin"|"org"|"wg",updated_at}], classes:{type:class}}` (read resource `workgroup.agent_profiles`); the built-in `task_orchestrator` only while the feature `task_handling` is on (ADR-1012 §6)
- Endpoint: `PUT /v1/workgroups/{wg}/agent-profiles/{name}`
  - Right: wg:write
  - Purpose: `{operations,reads}` → `{}`; unknown types `400 request_invalid` with pointers, a built-in name `400 request_invalid` `/name`; audited `agent_profile.set`
- Endpoint: `DELETE /v1/workgroups/{wg}/agent-profiles/{name}`
  - Right: wg:write
  - Purpose: `{}`; unknown `404`; audited `agent_profile.delete`
- Endpoint: `PUT /v1/orgs/{org}/agent-profiles/{name}`, `DELETE …`
  - Right: org:admin
  - Purpose: the same for the organization
- Endpoint: `PUT /v1/tasks/{task}/agent-profile`
  - Right: wg:write
  - Purpose: `{profile: name|null}` → `{profile: snapshot|null}`; resolves the name in the task's workgroup (`404` unknown), stores the snapshot on the task (its main sessions), sends the `task` frame and `reconcile {}` to the task's devices; assigning passes the feature gate `agent.profiles` (`409 peer_outdated`); audited `task.agent_profile`;
    on an analysis task only a profile within its snapshot, else `403 forbidden` with detail `{reason:"analysis"}` (ADR-097 §2); never to the built-in `orchestrator` and never on a task with it, `403 forbidden` with detail `{reason:"orchestrator"}` (ADR-320 §3)

Assignments are snapshots: a later change of a definition never changes them.
The **effective profile** of a session
is the intersection of the task's snapshot and every snapshot along its chain of parents (a child started with a
`profile` of its own keeps it in `session.agent_profile`): the types all allow, the narrowest reach.
The one exception
(ADR-1012 §2): the main session of a task whose `handling` is `orchestrator` also has the built-in `task_orchestrator`
as its innermost snapshot, computed from the task's handling and never stored, so its children do not inherit it.
Task and session rows carry `agent_profile` (null without).
The device state carries the section `agent_profiles` (§6.1): the effective profile of every session of the device and
what every name resolves to in each assigned workgroup.
To a device that announced `profile.tools` a profile there and in the registration's `child_profile` also carries what the hub decided a device applies beyond the types
(`contracts/common.json#/$defs/device_agent_profile`, rule E-76, ADR-1012 §2), each field only when set:
`withheld_tools` (the agent's own tools the guest withholds), `brief` (the brief of the rules the guest gives a main
session) and `children_at_hub` (the runner leaves the check of a child profile to the hub) - for the computed
`task_orchestrator` `["Edit","NotebookEdit","Write"]`, `"orchestrator_session"` and `true`, so only the main session of
a task handled by an orchestrator session gets them; an older device gets the profile without them.

### 4.14 Support **(new, ADR-096)**

- Method and path: `GET /v1/support/releases`
  - Auth, right: browser, `user` (an active support person)
  - Answer: `{releases: [{org_id, wg_id, access, granted_seq, granted_at}]}`, newest first; `404 not_found` for every other user
- Method and path: `GET /v1/orgs/{org}/support`
  - Auth, right: browser, `org:member`
  - Answer: `{releases: [{wg_id, access, granted_seq, granted_at}], people: [{user_id, name}]}` (the current roster)
- Method and path: `PUT /v1/platform/support/{user}`
  - Auth, right: root
  - Answer: body `{name}` (1–64 characters, no control characters); `{user_id, name, active}`; `404 not_found` for a user that never held the role; audit `support.name` without the name

Releases go through `POST /v1/orgs/{org}/log` (entries `support_grant`/`support_revoke` with wraps and the
`support.info` event in `events`).
A support person holds `wg:read`/`task:read` on a released workgroup and – on
`POST /v1/tasks/{task}/prompts` and the workgroup whiteboard kinds of `POST /v1/events` only – the write rights under a
`write` release; `GET /v1/orgs/{org}/log` is open to it with the right `org:support` (an active release in the org).
Every other route answers as for an outsider (`404`/`403`).
The browser live channel stays members-only: the support
view reads by polling, each read recorded in the read log.
Notifications `support.release`, `support.access`,
`support.people` (02-data-model.md §2.6).

### 4.15 Working modes **(new, ADR-098, KOR-75)**

The catalogue, the ways of choosing and the drivers are specified in [18-working-modes.md](18-working-modes.md).

- Method and path: `GET /v1/modes`
  - Auth, right: browser, `user`
  - Answer: `{modes: [entry of contracts/modes/mode.json#/$defs/listed]}` in catalogue order: each entry with `needs_all`, every mode it needs directly or through another, each once in dependency order (depth first, the direct needs in their order, each mode after the modes it needs, so switching them on in this order and then the entry meets every need;
    computed by the hub, E-58 – the web and the agent tool show it); an entry with `test: true` only with `AGENT_HUB_MODES_TEST=1` (read resource `modes`)
- Method and path: `PUT /v1/tasks/{task}/modes/{mode}`
  - Auth, right: browser, `wg:write` (`task:write`)
  - Answer: body `{}` → `{mode: task_mode}`; way `web` (browser) or `tool` (a person's agent); an agent paired in a session `403 mode_needs_instruction` unless it passes on a mode of its own task with `passes_on` to a task it created (way `inherited`); unknown mode `404`; needs off `409 mode_needs` with `detail.modes`; a repetition answers the record unchanged; audit `task.mode_on`;
    the `task` frame and `reconcile {}` to the task's devices
- Method and path: `DELETE /v1/tasks/{task}/modes/{mode}`
  - Auth, right: browser, `wg:write`
  - Answer: `{}`; also when off already; reason `person` (`session` for a session's agent); audit `task.mode_off`
- Method and path: `GET /v1/tasks/{task}/monitor` **(ADR-940)**
  - Auth, right: browser, `task:read`
  - Answer: `{monitor}` (`common.json#/$defs/monitor`): state (`off` while the mode is off or the task is closed: closing the task ends the monitor) and reason, interval, bounds, check version, last run, success and hit, the open hits by digest, wakes of the last hour, cost of the UTC day; a task with the mode on and no row yet shows the defaults and writes nothing;
    `404` for a task that never had the mode (read resource `task.monitor`)
- Method and path: `PUT /v1/tasks/{task}/monitor` **(ADR-940)**
  - Auth, right: browser, `wg:write` (`task:write`)
  - Answer: `{paused?, interval_s?, wakes_per_hour?, daily_cost_cap_micro_usd?}` (at least one) → `{monitor}`; pause (reason `person`) and resume (the next run at once; at the daily cost cap the cap counts afresh from the resume); `409 conflict` reason `monitor_off` while the mode is off or the task is closed (nothing is written);
    the hosted orchestrator's agent sets every field for its user (ADR-1528); audit `monitor.update` (the changed fields) and `monitor.state`; the task's devices get `reconcile {}`
- Method and path: `GET /v1/monitors` **(ADR-940)**
  - Auth, right: browser, `user`
  - Answer: `{monitors: [monitor], total, by_state: {running, degraded, stale, paused, off}, truncated}`: the monitors of the tasks the user reads (a record, or the mode on without one yet: the defaults, as the task route shows them), the newest change first, at most 100;
    `total` and `by_state` count every monitor of those tasks (the state as `monitor` names it), `truncated` is true when the list leaves some out - all read from the database at request time with the readability rule of the items (`task:read` on the task's workgroup) (read resource `monitors`)

`POST /v1/tasks` takes the optional `modes` (names, at most 16): the creating person chooses them in the same
transaction (ways as above).
The task row carries `modes` (`task_mode` list) while at least one is on.
`AGENT_HUB_MODES_TEST` (`0`/`1`, default `0`) is a hub setting of §2.

### 4.15a Task handling **(new, ADR-1012, rule E-82; feature switch `task_handling`)**

A task's `handling` is `todo` (only the task), `session` (one session works on it) or `orchestrator` (a main session
with the computed built-in profile `task_orchestrator`, §4.13).
The task row always carries it (`task_row.handling`).

- Method and path: `POST /v1/tasks`
  - Auth, right: browser, `wg:write`
  - Answer: optional `handling`: a captured task (only `task.meta`, no `start`) only `todo` (the default); with the prompt or `start: true` `session` or `orchestrator`, default the organization's `default_handling` (`session` when that is `todo`); `orchestrator: true` and `analysis` only `session`; else `400 request_invalid` at `/handling`; a repetition names the same value (`409 id_conflict`);
    audit `task.create` with `handling` when the request named it.
    While the feature is off the field is refused at `/handling`.
    A task with its prompt or `start` and no `model_id` (the handling named or preselected) stores the organization's `session_model` or `orchestrator_model` as its model when the feature is on - whatever the devices announced, no device gate decides it:
    a role model (`model_by_role`) is a preference, the placement treats the task like one without a model, and the session does not require it (ADR-1012 §4); the hosted orchestrator's task and an analysis keep the owner's default.
    While the feature is off no preselection applies: `session`
- Method and path: `PUT /v1/tasks/{task}/handling`
  - Auth, right: browser, `task:write`
  - Answer: body `{handling}` → `{task}`; `409 conflict` with `detail.reason: "running"` while a main session of the task has not ended; `403 forbidden` with `detail.reason` `orchestrator` (the hosted orchestrator's task) or `analysis`; a closed task `409 conflict` with `detail.reason: "closed"`; `todo` for a task that already had a main session `409 conflict` with `detail.reason: "started"`;
    a change between `session` and `orchestrator` of a task whose model the hub stored as a role model (`model_by_role`) stores the new role's model (audit `task.model`), a model the person chose stays (`PUT /v1/tasks/{task}/model` clears the mark); audit `task.handling {handling}` (none for an unchanged value); the `task` frame.
    Feature route
- Method and path: `GET /v1/orgs/{org}/task-handling`
  - Auth, right: browser, `org:member`
  - Answer: `{settings: {orchestrator_model, executor_model, session_model, default_handling}, defaults: {the same four}, stored, set_at}` (read resource `org.task_handling`); `defaults` are DFX's (`claude-fable-5-2`, `claude-opus-5-5`, `claude-opus-5-5`, `session`), `settings` the organization's row or the defaults, `stored` whether a row exists, `set_at` its time or null.
    Since the ADR-1012 amendment of 2026-12-23 these `defaults` are `claude-fable-5-2`, `claude-opus-5-6`, `claude-opus-5-6`, `session`.
    Feature route
- Method and path: `PUT /v1/orgs/{org}/task-handling`
  - Auth, right: browser, `org:admin`
  - Answer: body with all four values → the answer of `GET`; a model the catalog allows for no access kind `400 params_invalid` at the field (the rule of ADR-641 §1); an unknown handling `400 request_invalid`; an unchanged setting writes nothing; audit `org.task_handling` with the changed values.
    Feature route

The first prompt (or `start_agent`) of a `todo` task makes it `session` in the same transaction (audit
`task.handling`); the first prompt of a captured task stores the role model of its handling when the task has no
model (while the feature is on).
A role model (`model_by_role`) and the executor model of a subagent of an orchestrator
task (`session.requested_by_role`) are preferences, not choices (ADR-1012 §4): the placement treats the task like one
without a model (any eligible device, also one without `task.model`; never `device_outdated` or `model_not_allowed`
for it), and the device state and the access decision name it without `model_required`, so the owner's fallback
settings apply.
A person's model (`PUT /v1/tasks/{task}/model`, which clears the mark, or a `model_id` of the request)
stays required and placed by ADR-641 §2.
The `executor_model` is stored as `session.requested_model` of every subagent of an
`orchestrator` task whose request names no `model_id`, at any depth - a child of the main session and a child of a
subagent that runs on the executor model; a subagent below one whose request named its own model follows that one
(its binding, ADR-791), unless a person chose the task's model, which it then runs on (required, no parent binding)
(`child_model` of §8.3).
`GET /v1/config` names the switch in
`features.task_handling`.

With the agent combinations of §4.6.8 (ADR-1027; ADR-1012 §7, the owner's decisions of 2026-12-13): (a) a task that
names no `model_id` takes the model of its workgroup's default combination when that names one - a choice, as
ADR-1027 stores it -, and the role model of its handling only when it gets no model at all; (b) an `orchestrator` task
runs only `claude-code`, like a captured task: `POST /v1/tasks` with `orchestrator` (named or preselected) and another
`agent_program` is `400 request_invalid` at `/agent_program`, a workgroup default of another program gives it
`claude-code`, and `PUT /v1/tasks/{task}/handling` with `orchestrator` for a task pinned to another program is `409
combination_unavailable` with `detail.reason: "profile"` (`session` and `todo` take any program); (c) a role model and
the executor model are stored only where the task's combination allows the model (`model_allowed` of §4.6.8), else
none - a task pinned to `codex-app-server`, or to `openrouter`/`platform`, gets no Claude role model.

### 4.16 Platform key **(new, ADR-470, rule E-50)**

The platform key `PK` and the users' credential keys sealed for it (04-crypto.md §4.15).
The hub stores certificates,
wraps and signatures and never a key; every recipient checks them again against the platform log it verified itself.

- Method and path: `GET /v1/platform/key`
  - Auth, right: root
  - Answer: `{keys: [certificate], wraps: [{epoch, device_id}]}`: the certificates oldest first and which platform device holds a wrap of which epoch (read resource `platform.key`)
- Method and path: `POST /v1/platform/key`
  - Auth, right: root
  - Answer: body `{certificate?, wraps}` (a certificate of an epoch above every stored one - the operator derives it from the device decertifications of its verified platform log, so epochs may leave gaps - whose `seq` is not beyond the platform-log head, or `null`; root-signed wraps of a stored epoch for active platform devices) → `{stored, ignored}`;
    a different certificate for a stored epoch or a wrong epoch `400 params_invalid`, a wrap for anything but an active platform device or an unknown epoch `400 wrap_unauthorized`, a bad signature `401 signature_invalid` (all or nothing); audit `platform_key.put` with `{epoch, wraps}`; hint `wraps` to each recipient
- Method and path: `GET /v1/device/platform-key`
  - Auth, right: device, `device` (validly certified platform devices only - `certified_seq` of ADR-471 -, else `404 not_found`)
  - Answer: `{keys, wraps: [{epoch, wrap, wrapped_by, sig}], missing: [device_id], cred_wraps: [{user_id, cred_epoch, platform_epoch, wrap, wrapped_by, sig}], next_after}`: the certificates, the device's own wraps (`wrapped_by` null:
    the root), the active platform devices without a wrap of the newest epoch and one page (at most 500, `?after=<user>:<cred epoch>:<platform epoch>`, ascending) of the credential keys sealed for an epoch the device holds (read resource `device.platform_key`)
- Method and path: `POST /v1/device/platform-key/wraps`
  - Auth, right: device, `device` (validly certified platform devices only - `certified_seq` of ADR-471 -, else `403 forbidden`)
  - Answer: body `{key_wraps, cred_wraps}` (each at most 1000) → `{stored, ignored}`; a key wrap needs an epoch the device holds and an active platform device as recipient, a credential key a user whose current `CK` epoch is not below `cred_epoch` and a stored `platform_epoch` (else `400 wrap_unauthorized`); every signature under the device's key (`401 signature_invalid`); all or nothing;
    audit `platform_key.wraps` with `{stored, ignored}`; hint `wraps` to the recipients (a credential key: every other platform device)

An active platform device may also read the records of every user it shares an organization with (with ADR-471 every
organization with platform access) with `GET /v1/device/credentials/{owner}/{kind}`, `GET /v1/device/github-identities`
and the device reads of subscriptions (right `device_eligible`, ADR-470 §4); once such a user's `CK` is sealed for the
platform key, these platform devices get the user's credential-change notices like the eligible devices.
Writes, device
requests and `GET /v1/me/devices` keep the eligibility of §4.10.

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4 and §5 (rule [E-62](../KONZEPT.md#e-62)): from step
> P5 a second key family, the central platform key (04-crypto.md §4.15), has certificates and wraps of its own, stored
> the same way and wrapped only for platform devices named in a root-signed central certificate; credential keys are
> sealed for it and no longer for the platform key above.
> From step P6 the hub refuses every wrap of either family and
> every `cred` wrap for a platform device without a central certificate, deletes those it holds and the sealed rows of
> the epochs of the platform key above once the central family covers them, and refuses such a device the credential
> reads and notices of this section.
> Since step P1 (built, §4.16a) the hub can route the device requests and
> operations that need a credential (`claude.login`, `credential.check`, `mailbox.check`, `github.connect`,
> the GitHub operations of §9, `mail.find`, `dfx.debug`, `web.request` of ADR-904 S1b and
> `mail.draft`, `mail.send`, `mail.label` of ADR-904 S2a, and `telegram.find`, `telegram.send` of ADR-904 S2b) to a
> central executor, and from P2 and
> P4 those of sessions on platform devices go only there (devices of an organization: ADR-538 §6, D-538-1).
> The device request `telegram.link` belongs to
> the Telegram bridge of ADR-706 and moves with it:
>
> The deviation from E-62 / ADR-538 named in ADR-706 (open owner decision): the runner device that serves the hosted
> orchestrator holds the bot token in plaintext, writes new versions of the `telegram_bot` record and handles the
> Telegram chat texts in plaintext; ADR-538 already places the bridge, its token and `telegram.link` at the central
> executor (Summary, §1, §4), only their package step (a §2 row and an entry in P4) waits for the owner's decision, and
> the deviation ends at the latest with P6, whose strip removes the credential cache the bridge reads the record
> through; the chat texts it handles are session content under ADR-538 §4a / P7
> (D-538-3).
> ADR-835 widens it: the same device downloads a linked account's voice messages with the token (`getFile`
> and the download) and carries the audio in memory, for the one hand-over only, to the orchestrator's guest, which
> transcribes it offline; the transcript becomes the prompt.
> The owner's options (ADR-706): A - a named, open deviation
> until the central executor runs the bridge, at the latest until P6, with its package step added to ADR-538; B - hold
> back polling, sending and linking until the central executor exists and ship only the parts without the token.
>
> This section describes the state built today.

### 4.16a Central executors **(new, ADR-538 steps P1 and P2, rule E-62)**

A central executor is a platform device the platform log certifies like every other and that a root-signed central
certificate names (04-crypto.md §4.15a).
The hub stores the certificate and never a key; it judges a certificate
**valid** while its device is an active platform device with a valid certification in the verified platform log
(`certified_seq` of ADR-471) made at or before the certificate's `seq` - a decertified device loses the role at once,
a recertified one needs a new certificate (`agent_hub.central`).
The hub keeps every certificate it stored (E-66) and
judges only the newest of each device, the one with the highest `seq`.

- Method and path: `GET /v1/platform/central`
  - Auth, right: root
  - Answer: `{certificates: [central_certificate], valid: [device_id]}`: the newest stored certificate of every device (by device; the older ones are kept but not listed) and the devices whose newest certificate is valid now (read resource `platform.central`)
- Method and path: `POST /v1/platform/central`
  - Auth, right: root
  - Answer: body `{certificate}` → `{stored}`: the signature must verify under the root key, the device must be an active platform device certified at or before `seq`, and `seq` must not lie beyond the platform-log head (`400 params_invalid` otherwise; a bad signature `401 signature_invalid`);
    the same bytes as the device's newest certificate again are `stored: false`, a higher `seq` is stored next to the older ones and takes their place, a `seq` at or below the newest with other bytes `400 params_invalid` (also when a concurrent request stored the same device and `seq` first; the same bytes then are `stored: false`); nothing is changed or deleted (E-66);
    audit `platform_central.put` `{seq, replaced}` with the device; hint `reconcile` to every active platform device
- Method and path: `GET /v1/platform/central-secrets`
  - Auth, right: root
  - Answer: `{secrets: [{id, kind, name, version, devices}]}`: the newest version of every central secret, metadata only (ADR-538 §5; read resource `platform.central_secrets`)
- Method and path: `POST /v1/platform/central-secrets`
  - Auth, right: root
  - Answer: body `{items}` (1-100 items of 04-crypto.md §4.15e) → `{results: [{id, device, version, result}]}`: `stored`, `kept`, `not_central`, `stale` or `conflict` (below); a bad signature `400 params_invalid`; audit `central_secret.put` `{stored, kept, refused}` when one was stored; hint `reconcile` to every executor that got one
- Method and path: `GET /v1/platform/build-rules` **(step P4)**
  - Auth, right: root
  - Answer: `{rules: [item], published: [{rule_id, label, image, head, digest, tag, at}]}`: the newest version of every build rule as its root-signed item of 04-crypto.md §4.15i, removed rules included, by label, and the newest image every external image rule published with its signed digest and revision tag (ADR-538 §4c; read resource `platform.build_rules`)
- Method and path: `POST /v1/platform/build-rules` **(step P4)**
  - Auth, right: root
  - Answer: body `{item}` (04-crypto.md §4.15i) → `{id, version, result, reason?}`: `stored`, `kept`, `stale`, `conflict` or `refused` with its reason (below); a bad signature `400 params_invalid`; audit `build_rule.put` `{result, version}` when it was stored
- Method and path: `GET /v1/device/central-secrets`
  - Auth, right: device:session
  - Answer: `{secrets}`: the items of the newest versions sealed to the asking device, only for a valid central executor that announced `central.secrets` (read resource `device.central_secrets`)
- Method and path: `POST /v1/device/renewal-handovers` **(step P2)**
  - Auth, right: device (an active platform device that may read the owner's records, else `403 forbidden`)
  - Answer: body `{subscription_id, owner_id, base_version, items: [{device, seq, sealed, sig}]}` (1 to 8 items; `seq` the executor's certification whose keys the item is sealed to) → `{handed, confirmed, outcome}`:
    a runner device hands a renewal of a further subscription it stored but the hub has not confirmed (ADR-092 §2) to the central executors, each item sealed to one executor's device key and signed by the sender (04-crypto.md §4.15c).
    `handed: false` (nothing stored): no central executor that takes the measurement is eligible for the owner, or the record is gone, primary or another owner's - the device writes the renewal itself as before.
    Otherwise every item for a central executor of the owner whose signature verifies (`401 signature_invalid` otherwise) is stored once per sender, record, replaced version, executor and the executor's valid certification `seq` (`hub.renewal_handover.executor_seq`;
    the same again changes nothing, an item for any other device or for an older certification of the executor is passed over, so an executor certified again with new keys gets a new copy); no such item at all: `400 params_invalid`.
    `confirmed` with its `outcome` once an executor ended it (`written`, `gone`, `superseded`) or the newest copy of every executor is `refused`: the device deletes its row; while one copy is refused and another - of another executor or of the same executor's newer certification - is still open it is `confirmed: false` and the device keeps its row.
    Audit `renewal_handover.put {subscription, base_version, executors}`; hint `reconcile` to the executors named
- Method and path: `POST /v1/device/renewal-handovers/confirm` **(step P2)**
  - Auth, right: device (the central executor that holds the copy - addressed to it and sealed to its valid certification, else `404 not_found`)
  - Answer: body `{handover_id, outcome}` with `written` (the hub holds the renewed version), `gone` (the record no longer exists), `superseded` (a newer login replaced the renewal) or `refused` (the hand-over does not verify or open on the executor, judged at the hub's platform-log head `central.platform_head` of §6.1) → `{}`:
    `written`, `gone` and `superseded` confirm every open hand-over of the same sender, record and replaced version, `refused` only the executor's own copy; a confirmation again changes nothing; nothing is deleted (E-66).
    Audit `renewal_handover.confirm {subscription, base_version, sender, outcome}`; hint `reconcile` to the sender
- Method and path: `POST /v1/device/minted-handovers` **(step P4)**
  - Auth, right: device (an active platform device that may read the owner's records, else `403 forbidden`)
  - Answer: body `{owner_id, ref, items: [{device, seq, sealed, sig}]}` (1 to 8 items; `ref` the reference the token's hash yields, `seq` the executor's certification whose keys the item is sealed to) → `{handed, confirmed, outcome}`:
    a runner device hands the hash of a GitHub token it minted through the device flow (`runner.github_minted`) to the central executors that take the revocation, each item sealed to one executor's device key and signed by the sender (04-crypto.md §4.15h).
    `handed: false` (nothing stored): no central executor that takes the revocation is eligible for the owner - the device keeps its row and revokes the token itself as before.
    Otherwise every item for such an executor whose signature verifies (`401 signature_invalid` otherwise) is stored once per sender, owner, reference, executor and the executor's valid certification `seq` (`hub.minted_handover`); an item for any other device or an older certification is passed over, and no such item at all is `400 params_invalid`.
    `confirmed: true` with `outcome: kept` once one executor kept the hash: only then the device deletes its row.
    `outcome: refused` with `confirmed: false` once the newest copy of every executor is refused: the device keeps its row and revokes the token itself; while a copy is open both are `false` and `null`, and only then are the executors named told to reconcile.
    Audit `minted_handover.put {owner, executors}`; hint `reconcile` to the executors named
- Method and path: `POST /v1/device/minted-handovers/confirm` **(step P4)**
  - Auth, right: device (the central executor that holds the copy - addressed to it and sealed to its valid certification, else `404 not_found`)
  - Answer: body `{handover_id, outcome}` with `kept` (the executor keeps the hash and revokes the token at GitHub on a disconnect) or `refused` (the hand-over does not verify or open on the executor, judged at the hub's platform-log head) → `{}`:
    each outcome closes only the executor's own copy, so every executor of the owner keeps the hash it can open; a confirmation again changes nothing; nothing is deleted (E-66).
    Audit `minted_handover.confirm {owner, sender, outcome}`; hint `reconcile` to the sender
- Method and path: `POST /v1/device/central-checks/route` **(ADR-538 §4b, step P4; `agent_hub.central.transfers`)**
  - Auth, right: device (the device of the session, a platform device that announced `central.handover`; another device, or one that did not announce it, `403 forbidden`; an unknown session `404 not_found`)
  - Answer: body `{operation_id, session_id, type}` → `{executor_id, seq, channel}`, `channel` the URL of the executor's archive channel as the executor reported it (routing metadata).
    `channel` is the newest address the executor reported in the outbox item `central_channel` (§6.1, `agent_hub.central.channel`), null while it reported none.
    The hub decides which central executor takes the operation, by the rule of the routing (§8.3), and records it with the operation's ID (metadata only, `hub.central_route`); the same request again answers the same route while the same device asks and its executor still serves the session under the same certification.
    A request of the device the session moved to, or after the executor was certified again, is a new route of that device and certification; only the device of the newest route sends the pre-check and reads its answer.
    An executor that no longer serves the session gets no route: the same request then names the next one as a new route.
    The same operation ID for another session or type is `409 id_conflict`.
    The device checks the named executor's central certificate and device key at `seq` against its own verified platform log (a check, never a choice) and the guest seals to exactly that executor.
    `executor_id` null: no executor serves the session now, and the device checks and registers the operation without `handover` as before.
- Method and path: `POST /v1/device/central-checks` **(ADR-538 §4b, step P4; `agent_hub.central.transfers`)**
  - Auth, right: device (the device the session runs on now; the operation's newest route must be of this device, else `404 not_found`)
  - Answer: body `{operation_id, items}` (`items` of 04-crypto.md §4.15g, kinds `params` and `gitstate`, each with one key entry, for the executor the route named; the body within the default limit of 1 MiB) → `{}`: the pre-check request of a handed-over session.
    The request holds exactly one item of kind `params` and at most one of kind `gitstate`, each naming the operation, the route's session and the sender of its kind (`guest`, `runner`), and always with a content within the relay's bound (below); a `gitstate` item above that bound seals only its transfer envelope (04-crypto.md §4.15g), so it has a content as well.
    An item whose key entry names another device or certification, or that breaks this form, is `400 params_invalid` and nothing is kept; otherwise the hub records the request's metadata without its items, keeps the items in the transfer relay, drops a pre-check answer of an earlier attempt it still holds and hints `reconcile` to the executor.
    The archive of a `github.commit` (`commit_snapshot`) or a `github.merge_base` (`workspace_listing`) goes up with the request over the archive channel (below), sealed to the same executor, never in this body.
    A `gitstate` item above 256 KiB (`merge_prep.changed` has no bound) goes up the same way, in the chunked form of 04-crypto.md §4.15f with kind `gitstate`; the body then carries a `gitstate` item whose content is only the envelope of that transfer (descriptor, kind and key item, 04-crypto.md §4.15g).
    When the named executor goes offline or loses its certificate before it answered, the device's `peek` of the answer is `{lost: "check_lost"}`: nothing ran, and the device fails the pre-check retryable; a new attempt starts with a new route.
- Method and path: `POST /v1/device/central-transfers/answer` **(ADR-538 §4b, step P4; `agent_hub.central.transfers`)**
  - Auth, right: device (the central executor the pre-check request or the operation is routed to, else `404 not_found`: for `check` the executor of the operation's newest route after its pre-check request came, for every other kind the executor the registration routed the operation to)
  - Answer: body `{operation_id, kind, sealed?, key?, sig?}` (each value at most 256 KiB measured on its encoded text, the body within the default limit of 1 MiB; a `result` or `gitstate` above that bound takes the chunked form, a `check` has no chunked path yet) → `{}`, with `kind` one of:
    - `check`: the pre-check answer of 04-crypto.md §4.15f, sealed to the session device's key;
    - `gitstate`: the git metadata answer of §4.15f, sealed to the session device's key, posted before the result event and again with every re-delivery, only for `github.checkout`, `github.merge_base` and `github.commit` (none for any other operation); above the relay's bound the seal of `{"large": {"bytes", "parts", "sha256"}}` with its key item as `key`, parts over the archive channel;
    - `result`: the result sealed to the boot key (§4.15f), also a re-delivered one, with `key` the key item of a data key when it has one;
    - `result_gone`: no `sealed`, the answer to a re-delivery whose own copy the executor no longer holds.
  - Form: `key` is `{sealed, sig}`, the key item of 04-crypto.md §4.15f with its own `central-answer-sig` of the kind `key`; `sealed` and `sig` are absent exactly for `result_gone`; another form is `400 params_invalid`.
  - Signature: `sig` (and a signature per `key`) is the executor's `central-answer-sig` of 04-crypto.md §4.15f for `check`, `gitstate` and `result`; the hub hands it on unchanged, and the session's runner takes no value whose signature does not verify against the executor's device key.
    `result_gone` carries no signature, because it carries no sealed bytes and the hub decides `gone` itself through `peek`, so a forged `result_gone` gains nothing beyond what the hub can do anyway (an `answer_lost`).
  - Large result: a sealed result above 256 KiB is no such value: its `result` is the seal to the boot key whose body names only the chunked form (`{"result": {"large": {"bytes", "parts", "sha256"}}, "type"}`, 04-crypto.md §4.15f kind `result`), next to the key item of its data key, and its parts travel over the archive channel (below).
    Both are ciphertext: nothing the relay holds names the size or the `sha256` of the result.
    A result is at most 64 MiB, so every result type has a path (`web.request`, `dfx.debug`, `mail.find` with bodies).
  - Effect: the hub records that the value came (metadata only, `hub.central_transfer`), keeps it in the transfer relay for the session's device, names it in that device's `central.transfers` and hints `reconcile` to it.
    The session's device is the one that asked for a re-delivery last, else the one that registered the operation; for `check` the device of the route.
    The device reads the value's entry in `central.transfers` of its desired state (§6.1) after the hint `reconcile`, and `peek` answers it.
    The executor posts the `gitstate` and the `result` before it reports the operation's result event and steps, so a result event the session's device sees has both in the relay unless the hub lost them.
    The session's device takes the `gitstate` first and holds it unapplied, hands the `result` to the guest, and writes the held values to its store only once the guest opened the result and imported its archive (05-runner.md §12.5).
- Method and path: `POST /v1/device/central-transfers/peek` **(ADR-538 §4b, step P4; `agent_hub.central.transfers`)**
  - Auth, right: device (the executor of the newest route for `params`, the device of the route for `check` once its pre-check request came and while the session runs on it, the session's device of the answer above for `gitstate` and `result`, else `404 not_found`)
  - Answer: body `{operation_id, kind}` → `{sealed}` or `{items}` without taking it, or one of:
    - `{pending: true}`: the hub's recorded request is open and no value came yet (a pre-check not answered, a result or a re-delivery not posted yet) - not a loss;
    - `{lost}` with `params_lost`, `check_lost`, `gitstate_lost` or `result_lost`: the hub recorded that the value came but no longer holds it (a restart), or the executor named for it went offline or lost its certificate before it answered;
    - `{gone: true}` for `result` or `gitstate` after a re-delivery: the executor answered `result_gone`, or 30 minutes passed since the hub recorded the request for re-delivery; the hub decides this, and only on this answer does the session's device fail the operation `answer_lost`.
      For `gitstate` this can come only while the result is still undelivered, since the device takes the `gitstate` before it hands the result to the guest; on `gone` for `gitstate` or `result` the device drops the held values, hands no result, marks the repository's merge state unknown and never keeps a stale preparation (ADR-538 §4b point 4).
- Method and path: `POST /v1/device/central-transfers/take` **(ADR-538 §4b, step P4; `agent_hub.central.transfers`)**
  - Auth, right: as `peek`
  - Answer: body `{operation_id, kind}` → `{}`: the receiver took the value it read with `peek` once it stored it or handed it on (the executor: once it kept the items sealed to itself for the execution; the session's device: once it holds the pre-check answer or the git metadata answer, or once the guest opened the result), and the relay drops it; a repetition changes nothing
    The hub records the take (metadata only); a later `peek` of the same value answers it `lost`.
- Method and path: `POST /v1/device/central-transfers/redeliver` **(ADR-538 §4b, step P4; `agent_hub.central.transfers`)**
  - Auth, right: device (the device the session of a handed-over operation that ended - `succeeded`, `failed` or `expired` - runs on now, after a move of the session the new one, else `404 not_found`; handed over: routed to a central executor at its registration, with a route of `central-checks/route`)
  - Answer: body `{operation_id, boot_key, boot_sig}` (the session's current boot key, signed by the requesting device, 04-crypto.md §4.15f) → `{}`: the hub records the request, its time and the requesting device (metadata only), lists it to the operation's executor in `central.redeliveries` with that `device_id`, hands `boot_sig` on and hints `reconcile` to the executor.
    The record keeps the key and the signature with the request (`hub.central_transfer`).
    It drops the result and the git metadata answer it still holds for the operation, so the device reads `pending` until the executor answered the request.
    The executor verifies `boot_sig` against the key of exactly the device the entry names, from its own verified platform log, seals its own copy of the result anew to that key and answers it as `result` (04-crypto.md §4.15f, re-delivery), or answers `result_gone`; the operation does not run again.
    With the result it seals its kept git metadata answer anew to the device key of that device and answers it as `gitstate`, signed as every answer.
    The executor keeps its own sealed copy of a result and its git metadata answer at least 30 minutes after the operation ended, so a re-delivery asked within that time finds them.
- The archive channel **(Target of ADR-538 §4b point 3, step P4; D-538-6 decided as option (a); built for the image builds of ADR-538 §4c point 4 by pull request #1632, not yet for the operations of handed-over sessions)**: not a route of the hub.
  - Where: the central executor's TLS front, beside the relay (`RELAY_URL` of ADR-538 §3a); the hub hands no byte of it and sees only metadata (operation, kind, size).
  - Address: the executor reports the URL of its channel - its setting `ARCHIVE_URL`, beside `RELAY_URL` - in the outbox item `central_channel {url, at}` (§6.1, accepted only from a valid central executor).
    Each report is appended as routing metadata and never changed or deleted (E-66), and the newest row per executor counts; the hub names it as routing metadata in the answer of `central-checks/route` (`channel`) and in the entries of `central.transfers`.
    The report of the address is built (`agent_runner.central.channel`, `agent_hub.central.channel`); the channel itself is not.
  - Authentication: the session's runner signs every request with its device key (the `agent-request-v1` form of device requests), and the executor verifies it against its verified platform log.
  - The executor signs every answer with its device key (`archive-channel`, 04-crypto.md §4.15f), and the runner checks that signature against the named executor's key in its verified platform log as well as the executor's central certificate and the TLS name of its front; a wrong address therefore gains nothing.
  - What it carries: the parts of the chunked form of 04-crypto.md §4.15f, as they are; any other request is refused with `404`.
  - Upwards it takes parts only of an operation the hub routed to that executor from that device or of a pre-check the hub named it for (`central.operations`, `central.checks`).
  - Downwards it gives the parts of a result (an archive or a large result) or of a large git metadata answer (kind `gitstate`) only to the device that registered the operation, as the `operations` entry it executed named it, or to a device a `central.redeliveries` entry names for that operation.
    After a move of the session that is the new device, which asked with `redeliver`; and it gives them only while the executor still keeps its copy of that result.
  - Bounds: an archive at most 512 MiB, a large result or git metadata at most 64 MiB, parts of at most 1 MiB in order, one transfer per operation and direction at a time; a broken transfer is sent again from its first part.
  - The image builds (built, `agent_runner.central.archive`): the executor listens on `ARCHIVE_LISTEN` with its own TLS front (`ARCHIVE_TLS`), at the URL of `ARCHIVE_URL`, under `/archive/v1/builds/<build_id>/`.
    - The TLS handshake runs in each connection's own thread within `TIMEOUT_S` (120 s), never in the accepting one; at most 64 connections at once, one over them is closed without an answer (#1771).
    - `POST .../ci_head` opens the head archive's transfer and answers `{descriptor: {bytes, parts, sha256}, key}`, the key item of `K` sealed to the device's key (04-crypto.md §4.15f), signed with `central-answer-sig` of kind `key` over the answer's bytes in the header `X-Agent-Signature`; `GET .../ci_head/<i>` answers part `i`, signed with `archive-channel`.
    - `POST .../ci_image` takes `{transfer}`, the envelope of the image archive (its descriptor and `K` sealed to the executor), and answers `{parts}` signed as above; `PUT .../ci_image/<i>` takes part `i` and answers its acknowledgement, signed with `archive-channel` over the part it took.
    - Every request names the device (`X-Agent-Device`) and the placement (`X-Agent-Placement`) and is signed by the device's key over `P‖"archive-request\0"‖canonical({build_id, device, executor, kind, method, part, placement, sha256, v: 1})` (`part` -1 for an opening, `sha256` of the body) in `X-Agent-Signature`.
    - The executor serves `ci_head` only to the device of the build's current placement while it builds and takes `ci_image` only from it while it uploads, by the orders of its own desired state; the image archive at most the rule's `max_bytes`, with the size and SHA-256 the device reported to the hub, renamed to its final name only after its last part.
    - Refusals (JSON `{error}`): `403` `signature_invalid`, `not_placed`; `409` `part_order`; `413` `oversized`; `404` `head_missing`; `400` `request_invalid`, `part_invalid`, `image_mismatch`, `image_incomplete`.

A valid central executor takes a function once its runner announces the feature of it (`Agent-Features`):
`requests` (`central.requests`: `GET /v1/me/devices?purpose=` prefers it for every purpose but `request`, §4.1),
`operations` (`central.operations`: credential operations are routed to it, §8.3), `pull_outcomes`
(`central.pull_outcomes`: named in the flag; `POST /v1/device/pr-outcomes` accepts the reports of every valid central
executor for sessions on platform devices, §6.1) and, since step P2, `measurement` (`central.measurement`: the
election of the device that measures and renews an owner's subscriptions - `quota_poll_owners` of §6.1, the `quota`
items and the renewal write of `PUT /v1/device/subscriptions/{id}` - runs among such executors only, for every owner
one of them is eligible for, online or not: a platform device that is none of them is no candidate then, so while
every executor of the owner is offline nobody measures; a device of an organization is no candidate then either
(the owner's order of 2026-12-21, "ich will jetzt die richtige lösung wo die abos auf dem hub gemanaged werden, nichts anderes"); an owner no such executor is eligible for keeps the election of before; the runner
devices hand their pending renewals over with the two endpoints above).
Since step P4 a valid central executor also takes `revocation` (`central.revocation`): the runner devices of the platform hand the hashes of the GitHub tokens they minted to the executors that announced it, with the two `minted-handovers` endpoints above, and such an executor revokes a token at GitHub on the owner's disconnect; without one nothing changes.
The section `central` of `GET /v1/device/state` (§6.1) names the
functions that run centrally now; a runner of a later step (P2-P4) stops doing what it names.
The flag is the same for
every platform device; what goes where is decided per item - an operation by the `executor_id` of its registration, a
device request by the hub's `preferred` device.
An operation routed to an executor that goes offline or loses its
certificate is not routed again in P1: it waits until the session's device reports it `expired`.
The scheduler never
places a session on a device a central certificate names (§4.6.2).
Devices of an organization are the recorded
exception of ADR-538 §6 until D-538-1: for them no function is central and nothing is routed.
Without a valid central
executor that announced a feature nothing changes.
**The central model relay** (ADR-538 §3a, step P3 part 2, function
`relay`, feature `central.relay`): the desired state of such an executor carries `central.relay {sessions:[{session_id,
device_id, org_id, owner_id, boot_key, family, access, grant_id}]}` - the live sessions on platform devices whose runner
announced `model.relay` and reported a boot key (outbox item `relay_key {session_id, boot_key, at}`), each with its
access order (`sessions[].access`), its provider family and the newest grant stored for its current key; the executor
posts the grants it issues (`POST /v1/device/relay-grants`, §6.1), and the runner of the session finds the newest
one for the key it reported last in `sessions[].relay {grant_id, boot_key, sealed}`.
A stored `relay_key` with a new
key of the session hints `reconcile` to the online executors that serve the relay, so they seal its grant at once
instead of at their next pass.
`access_observation` and
`access_refused` are taken from such an executor for the sessions it serves.
**The operator's secrets** (ADR-538 §2
and §5, function `secrets`, feature `central.secrets`): `POST /v1/platform/central-secrets` (root) stores items
`{id, version, kind, name, created_at, device, sealed, sig}` (04-crypto.md §4.15e) - only root-signed ones for a valid
central executor (`not_central`), never below the newest version (`stale`), the same bytes again `kept`, another item
of a stored version and recipient `conflict`; `GET /v1/platform/central-secrets` (root, read
`platform.central_secrets`) lists the newest version of every secret without its ciphertext; `GET
/v1/device/central-secrets` (read `device.central_secrets`) gives a valid central executor that announced
`central.secrets` the items of the newest versions sealed to it, any other device none.
The kinds are `platform_model_key`, `platform_management_key`, `operator_subscription` and, for the image builds of ADR-538 §4c (step P4), `registry_token` and `github_app` (hub migration `20261216102453_central_build_records`); the hub stores and lists them alike and opens none.
**The build rules** (ADR-538 §4c point 1, step P4): `POST /v1/platform/build-rules` (root) stores one version `{item: {id, version, label, removed, rule, created_at, sig}}` of a build rule signed by the platform root (04-crypto.md §4.15i), in clear in `hub.build_rule`, appended and never changed (E-66).
It answers `{id, version, result}`: `stored`, `kept` (the same item again), `stale` (below the newest version) or `conflict` (another item of a stored version).
A rule it does not take is `refused` with `reason`: the content check (`build_branch_production`, `build_tag_reserved`, `vm_size_invalid`, `build_rule_invalid`).
The checks across the rules refuse with `build_rule_conflict` (the image and tag, the image from another repository, or the branch of the same repository of another rule in force), `label_taken` (a version of another ID ever carried the label: a label belongs to one ID for good), `label_changed` (the version renames its rule) or `task_unknown` (the rule's fixed task does not exist).
An item the root did not sign is `params_invalid`.
`GET /v1/platform/build-rules` (root, read `platform.build_rules`) lists the newest version of every rule as its signed item, removed rules (`removed` true, `rule` null) included, by label.
It lists in `published` the newest image every external image rule published, `{rule_id, label, image, head, digest, tag, at}`: the digest the executor signed and read back and its immutable revision tag, the reference a consumer pins (ADR-538 §4c, amendment of #1632).
A rule is a branch rule, or with `kind` `external` an external image rule (04-crypto.md §4.15i); the route stores exactly the fields the root signed.
The hub names `secrets` only
while such an executor is online (the presence rule of the routing, §8.3) and holds the newest version of both the
platform key and the management key (metadata of `hub.central_secret`); before the operator imported both, every
runner device keeps issuing DFX keys and measuring the spend with its own files.
While `secrets` is named, a runner
device of the platform issues no DFX key and measures no spend.
A central executor serves the relay (the list, the
grants, the reports) likewise only while it is online, so the sessions of a crashed one go to another executor; and
the hub names `relay` only while a valid central executor that announced `central.relay` is online - when none is,
the runners provision their sessions directly again and return to the relay once one is online.
The operator names a central executor with
`agent-hub platform central --device ID`, which signs the certificate at the head of the platform log it verified
itself.
The external image rules (amendment of #1632) store no central secret: their credentials stay on the executor's own device, in its secrets socket (`agent_runner.central.credsocket`).

**The operation protocol** (ADR-538 §4b, step P4; `limits.api` 6): the transfer relay and the six routes above marked as step P4 are built (`agent_hub.central.transfer`, `agent_hub.central.transfers`).
The hub's side of the hand-over of a registration is built as well (`handover`, `boot_key`, `boot_sig`, §8.3): the registration is routed only to the executor of the operation's newest route, else `rejected` with `params_lost` (`agent_hub.central.store.route_operation`).
The fields of `central` `api` 3 (§6.1, `agent_hub.central.device_state`) and the outbox item `central_channel` (`agent_hub.central.channel`, `agent_runner.central.channel`) are built as well.
Not built yet are the runner's hand-over and the archive channel; until they are, no runner hands an operation over and nothing reaches the routes.
The content of a handed-over operation passes the hub only in the **transfer relay**, a store in the memory of the hub's process like the laptop bridge's (`agent_hub.hostbridge.relay`).
It holds the items of a pre-check request for the executor (`params`), the executor's pre-check answer (`check`), its git metadata answer (`gitstate`) and its result (`result`), each signed by the executor where it comes from it, keyed by operation and kind, never written to a table and never opened by the hub, which checks only their form and size.
Each item's content is sealed once under a data key, and that key to the one executor the hub named for the operation (04-crypto.md §4.15g, `central-checks/route`); the device chooses no recipient (rule E-76); every request and answer of the protocol stays within the default body limit of 1 MiB, so none is a large transfer of ADR-1191 §5.
A value is read with `peek` and taken with `take` once the receiver stored or handed it on, as the laptop bridge's poll takes its parameters only after its transaction committed; it leaves the relay when taken, when its operation ends otherwise, or at the latest 30 minutes after it came, above the 29 minutes after which an accepted operation is no longer executed (ADR-798 §5).
A value also leaves when a new pre-check request comes (an answer of the earlier attempt) and when a re-delivery is asked (a result or git metadata answer held for an earlier key).
When its operation reaches a final state, the relay drops its pre-check items and pre-check answer; its result and git metadata answer stay for their delivery and re-delivery until taken or 30 minutes after they came (`agent_hub.central.signals`, the signal `operation.finished`).
The relay's bound of 256 KiB is measured on each value as it travels, its encoded text in the body, and every body stays within the default limit of 1 MiB, so a value holds at most 196608 bytes (192 KiB) of sealed content; a larger result or git metadata answer takes the chunked form, a larger pre-check answer or `params` item is refused.
A result or git metadata answer above the bound takes the chunked form over the archive channel; a pre-check answer and a `params` item have no chunked path yet, which the pull request of the pre-check decides.
A value above the bound is `400 params_invalid` with its pointer, and with the reason `chunked_form` only where the chunked form exists (`result`, `gitstate`, a `gitstate` item).
The hub records, as metadata, each request that waits for a value and when its value came, and answers `peek` from that record: `pending` while the request is open and nothing came, `lost` only when the value came and the relay no longer holds it or the named executor was lost, and `gone` as the route says; a device applies no time of its own (rule E-76).
A restart of the hub loses what it held, and the outcome depends on whether the operation ran, as with the laptop bridge's `params_lost` and `answer_lost`:

- `params` or `check` lost: nothing ran; the executor answers the pre-check `params_lost`, or the session's device fails the pre-check `check_lost`, both retryable;
- `result` or `gitstate` lost: the operation ran and is never failed as retryable; the session's device asks for both again (`redeliver`) with the session's current boot key and its signature, and the executor answers both from its own sealed copies;
- only when the hub answers `gone` does the session's device fail the operation `answer_lost`, whose message says that it ran and that its effect is checked before it is asked again; it then drops any git metadata it holds unapplied and marks the repository's merge state unknown.

Every route of the protocol answers at once (ADR-1191); a party learns of a new value through the hint `reconcile` and its desired state and then reads it.
The section `central` of `GET /v1/device/state` (§6.1, `api` 3) carries the fields of the protocol; each list is at most `PAGE` entries.
Outcome reads and the branch keeper (ADR-538 §4b points 6 and 7): by rule E-88 the outcomes and obligations of merged pull requests come from the hub's state ([ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) P8), and the branch keeper left the runner with ADR-1316 P9a (D-4); this protocol adds no route or list for them.
The keeper's archives (`keeper_export`, `keeper_import`) were never produced and are no kind of 04-crypto.md §4.15f any more: a header that names one is `header_invalid`.

### 4.17 GitHub webhooks **(new, ADR-798 addendum 1)**

GitHub tells the hub when something changes; the central executors read what changed from the feed of §6.1
(`GET /v1/device/github-events`).
The hub makes and keeps each hook's secret; it never reaches a device.

- Method and path: `POST /v1/github/webhooks`
  - Auth, right: anon (rate class `webhook`: 3 000 per minute and source), verified by `X-Hub-Signature-256`
  - Answer: GitHub's delivery of any event (`X-GitHub-Event` matching `^[a-z][a-z0-9_]{0,63}$`, `X-GitHub-Delivery`, `Content-Type: application/json`, body at most 1 MiB, else `413 size_exceeded`) → `{status:"stored",seq}`, `seq` the delivery's place in `hub.github_delivery_raw` **(ADR-1937 W1)**;
    refused and counted by reason: headers `400 request_invalid`, a signature of no active hook `401 signature_invalid`, a body that is no JSON object `400 request_invalid`, an owner other than the hook's `403 forbidden`, a delivery ID stored before `409 id_conflict`;
    since 2026-12-22, while the switch `github_hook_kinds` is on (ADR-1937 section 4.3, ADR-2032 S2), a delivery verified by an `app` hook is checked against the installation it names (`installation.id`) instead of an owner:
    the App webhook's own `ping`, which names no installation, is accepted when its `hook.app_id` is the hook's App, its row stored as the hook's owner's (the account the App belongs to);
    any other delivery of an installation that no public organization has bound to the hook's App, or of none (`github_app_authorization`, `security_advisory`, a `ping` of another App), is `403 forbidden`, counted with the reason `installation`;
    a delivery of a bound installation that names no owner (a repository whose owner login differs from its full name; `installation`, `installation_repositories` and `installation_target` name the account of their installation, never their sender) is `403 forbidden`, counted with the reason `owner`;
    the binding is an organization admin's unverified choice (Review 1 of #2092, `agent_hub.webhooks.store.BOUND_LOCK`); it is checked only after the signature verified and the body was parsed, in the first statement of the store transaction together with the order's lock, and a refusal for it is counted in that transaction:
    a stored delivery makes 10 statements through either kind of hook, a refused one 8, a refusal `installation` or `owner` of a named installation 9;
    stores the delivery completely and in the clear in one statement - GitHub's headers with the signature, the body byte for byte, its size and SHA-256, event, action, owner and repository (`hub.github_delivery_raw`, rule E-94) - counts it by its event and answers; audit: the generic row;
    nothing that uses the delivery runs in the request: after the commit the job `webhooks.relay` hands each stored delivery on in the order of arrival, once (ADR-1937 section 4.5):
    a delivery of `check_run`, `check_suite`, `workflow_run`, `status`, `pull_request`, `pull_request_review`, `pull_request_review_comment`, `issue_comment`, `push`, `issues` or `ping` gets its feed row,
    with the routed fields (repository, head commit, pull request number, state) only sealed for the newest certified epoch of the platform key (`hub.github_delivery`, `04-crypto.md` §4.15), and every active platform device the hint `github_events`;
    every other event is stored and handed to no reader;
    since 2026-12-22 (ADR-2032 S2) a delivery that came through an `app` hook is fed but never handed to the pull reader until package S5 (`agent_hub.webhooks.relay.APP_HOOK_HANDOFF`): the relay counts it in `hub.github_delivery_count` with the outcome `handoff_skipped` and the reason `app_hook` (metric `agent_hub_github_handoff_skipped_total`) and moves on;
    a stored delivery of a listed core repository (`hub.core_repo`, ADR-1137 section 3) is handed in the relay's transaction to the hub's pull reader (`agent_hub.pulls.handoff`):
    a `pull_request` payload's fields are written into `hub.core_pull` when its `updated_at` is not older than the stored one,
    `check_run`, `check_suite` and `status` into `hub.core_check` with the CI rollup of every pull request and listed branch of that head computed again, reading and writing only the rows whose rollup changes (a re-run takes the row of its check suite, and only the newest run of a name counts),
    a `push` to a listed branch sets the branch's head only while the stored head is NULL or the payload's `before` (else the queued branch read decides) and marks the merge state of its open pull requests not current,
    each change a row of `hub.core_pull_change` with cause `delivery`;
    the one-review waiver follows `hub.core_repo.one_review_authors`, and while that list is not read yet only the stored `merge_ready` stays where the waiver alone would decide it, the class derived without the waiver (`waiting` as `merge_ready` when the kept flag is true), each class change a row;
    after the commit the reads GitHub must answer go into the reader's dirty queue (`agent_hub.pulls.queue`):
    the pull request for `pull_request`, a review, a review comment or a comment,
    every open pull request of the head for a completed check suite, one whose CI state changed at most every 30 seconds for any other check event,
    the branch and the pull requests into it or of it for a push, the repository for `issues`;
    any error of the hand-off rolls back the hand-off only and is counted in `hub.github_delivery_count` with the outcome `handoff_failed` by event (metric `agent_hub_github_handoff_failures_total`, rule `agent-hub-github-handoff-failed`);
    any other error of the relay's step (the feed row, a database or hub state) rolls the whole step back, the relay's position stays and the next pass hands that delivery on again, so the feed never skips one; the delivery is stored all the same
- Method and path: `POST /v1/platform/github-hooks`
  - Auth, right: browser, `platform:operator`
  - Answer: body `{owner}` (a GitHub login) → `{id, owner, url, content_type, events, secret, rotated}`: the hub's new secret (64 hex characters) answered only this once; older hooks of the owner stay valid one more day (`rotated`); at most 20 active (`413 quota_exceeded`); audit `github_hook.create {owner, rotated}`
    Since 2026-12-22 (ADR-2032 S2): body `{owner, kind?, app_id?}` → `{id, owner, kind, app_id?, url, content_type, events, secret, rotated}`;
    `kind` `owner` (the default) or `app` with `app_id`, the App's numeric ID (1 to 2^53-1, a safe integer, since the audit chain and the answers take no larger one; `owner` then the account the App belongs to), only while the switch `github_hook_kinds` is on;
    an `owner` hook with `app_id`, an `app` hook without it (the two branches of the request contract's `anyOf`) or while the switch is off `400 request_invalid`;
    a new `app` hook rotates the older ones of its App, a new `owner` hook those of its owner, never one of the other kind; audit `github_hook.create {owner, rotated, kind, app_id?}`
- Method and path: `GET /v1/platform/github-hooks`
  - Auth, right: browser, `platform:admin`
  - Answer: `{hooks:[{id, owner, kind, app_id?, created_at, retired_at?, active, deliveries, last_delivery_at?}], truncated}` the newest 100, `truncated` when older ones were left out, never a secret (read resource `platform.github_hooks`)
    Since 2026-12-22 (ADR-1937 section 4.3, ADR-2032 S2) each hook names its `kind`, `owner` or `app`, and an `app` hook its `app_id`, two columns of the hook's own row read in the same statement.
    Since 2026-12-22 (the repair of V-PR2114 of `hub-call-inventory.md`) `deliveries` and `last_delivery_at` are read by key from `hub.github_hook_delivered`, which the feed's write keeps, not counted from the feed at each request; the answer is the same.
- Method and path: `POST /v1/platform/github-hooks/{id}/retire`
  - Auth, right: browser, `platform:operator`
  - Answer: `{}` → `{id, retired:true}`; an unknown or ended hook `404 not_found`; audit `github_hook.retire {owner}`
- Method and path: `GET /v1/platform/github-budgets`
  - Auth, right: browser, `platform:admin`
  - Answer: `{budgets:[{identity, resource, limit, remaining, reset_at, sessions, devices, rates, floors, held, longest, low, person_held}], apps:[{slug, missing}], owners:[{owner, open, silent_s, silent}]}` (the webhook alarms of ADR-1051 §7 besides): every GitHub budget a central executor reported within two minutes, merged across the executors (ADR-1051):
    the requests per hour and the floors of the lanes, the holds and the longest hold per lane of the last 15 minutes, and the alarms (`low`: below 30 % more than 15 minutes before the reset; `person_held`: a read or a write was held) (read resource `platform.github_budgets`)
- Method and path: `GET /v1/platform/github-mirror` **(new, ADR-2032 S1a; feature `github_delivery_ledger`)**
  - Auth, right: browser, `platform:admin`
  - Answer: `{as_of, newest_delivery_at?, hooks:[{hook, kind, healthy, reasons, walking, compared_through?, compared_at?, listed_at?, open:{failed, signature, unstored}, error?:{code, at}, import?:{reason, at}}], gaps:[{hook, delivery_id, event?, action?, reason, http_status, delivered_at, listed_at}], truncated}` (read resource `platform.github_mirror`):
    the ledger of GitHub's deliveries (`agent_hub.deliveryledger`), from the hub's rows only, nothing read at GitHub and nothing of a delivery's body;
    per webhook whose list of deliveries the hub compares (`hub.gh_hook_health`, at most 50; `kind` `app` or `owner`; until decision O-3 of ADR-2032 is built only `app:<App ID>`, the webhook of a GitHub App the hub holds the key of) whether it is healthy and the reasons it is not:
    `not_compared` (its list was not compared within 90 seconds), `list_failed` (a list request failed since the last answered one), `missing` (open gaps of deliveries GitHub could not deliver), `signature` (open gaps of deliveries the route refused for their signature),
    `unstored` (open gaps of deliveries GitHub lists as answered `2XX` that the hub does not hold), `import` (a walk asked for an import within the last 600 seconds), `budget_unknown` (the pass's last reading of the App's budget was missing; it reads one page a pass);
    S1a redelivers nothing: an open gap closes when a person redelivers its delivery from GitHub's list, else after GitHub's three days, so its activation beyond the development hub follows S1c, the redelivery;
    `compared_through` is GitHub's time of the newest delivery the last complete walk compared (the name of the plan's section 7, step 4), `http_status` GitHub's recorded answer of the route (0: none);
    the newest open gaps of every hook (`hub.gh_delivery_gap`, at most 50, `truncated` when older ones were left out); the arrival of the newest stored delivery.
    Off, the route does not exist (`404 not_found`).
    Amended on 2026-12-23: decision O-3 of ADR-2032 is yes for the permissions of the App; the list of the owners' webhooks (kind `owner`) needs the exception from E-62 and KM-36 for that access, which stays open until KONZEPT E-62 names it, and is not built before then.
    While the switch `github_mirror` is on as well (ADR-2032 S3a, #2110), the answer also carries `mirror:{position, behind, lag_seconds, deliveries:[{outcome, name, count}], deliveries_truncated, ties:[{table, count}],`
    `reasons:[{kind, cause, count}], differences:[{subject, cause, count}], differences_found:[{subject, cause, count}], rebuild}`, the mirror's figures as the hub's textfile names them (`agent_hub.ghmirror.figures`):
    the `seq` of the last stored delivery the projector took, how many it has not taken yet and the age of the oldest of them in seconds;
    the deliveries it took by outcome in the order `failed`, `unreadable`, `projected`, `skipped`, then by event or action, at most 100 cut from the end - the tail of the skipped names first (`deliveries_truncated` when more were counted); the ties by table; the open reasons by kind and cause;
    the comparison's current differences and every change of a row to a difference counted so far, by subject and cause; the state of a rebuild (`none`, `requested`, `clearing`, `replaying`).
    While `github_mirror` is off, `mirror` is absent and no statement of the mirror runs; nothing of it is served from the mirror's facts, only these counts.
    The counts are the running totals of `hub.gh_total` (`agent_hub.ghmirror.totals`, at most 303 rows), never a count of the rows they total; an outcome names at most 60 events or actions, every further one under the name `other`.
    Since ADR-2032 S4 (#2256) the totals hold at most `totals.ROWS_MAX` rows, 321.
    Since ADR-2032 S4 the ties also name S4's three tables and the reasons its three kinds.
- Method and path: `GET /v1/platform/github-capacity?hours=<1-168>` **(new, ADR-1914)**
  - Auth, right: browser, `platform:admin`
  - Answer: `{hours, target_share, budgets:[{identity, resource, limit, summary, hours, limits}]}`: the consumption of every GitHub credential per hour against the limit GitHub names, for the last `hours` hours (default 168, the current hour included; `hub.github_budget_hour`, `agent_hub.github_budgets.capacity`).
    `summary` is `{hours, peak_hour, peak_used, peak_share, p95_used, p95_share, margin_at_peak, margin_at_peak_share, person_held_hours, held, over_target}`, `limits` is `[{at, limit}]`.
    `hours` is `[{hour, limit, used, share, margin, margin_share, counted, held, longest}]`.
    The identities are those the central executors reported and those of the hub's own GitHub clients (ADR-1914 section 2a: an installation `installation:<id>`, an App's own bucket `app:<id>`).
    `used` is the highest consumption GitHub named in a window that touched the hour (the limit minus the remaining of that one word, `limit` its limit), `margin` that word's remaining; `counted` and `held` are the requests the executors and the hub's own clients sent and held per lane (held requests are unmet demand), `longest` the longest hold in seconds.
    The summary names the peak hour, the 95th percentile hour (nearest rank), the margin at the peak in requests and as a share, the hours with a hold of the lane `write` or `read` (each a defect) and `over_target`: the peak is above `target_share` (60 %, ADR-1914 section 3).
    `limits` lists the newest 50 changes per budget of the limit a live word of GitHub named (`x-ratelimit-limit`) within the window, oldest first, taken from at most the newest 2,000 rows of `hub.github_limit_change` in the window, so a change of an installation's limit is visible.
    Another `hours` is `400 request_invalid` (read resource `platform.github_capacity`; the agent tool's `github capacity` prints it)

- Method and path: `GET /v1/platform/github-capacity/breakdown?identity=<id>&resource=<r>&hours=<1-24>&top=<1-25>` **(new, ADR-1914 addendum)**
  - Auth, right: browser, `platform:admin`
  - Answer: `{identity, resource, hours, top, total, by_hour:[{hour, ...}]}`, each part `{outcomes, saved, saved_share, background_share, endpoints:[{endpoint, counted, total}], callers:[{kind, counted, total}], tasks:[{task_id, counted}], untasked}`: one credential's requests per hour and over the window (`hub.github_call_hour`, `hub.github_task_hour`, `agent_hub.github_budgets.breakdown`).
    `outcomes` counts `counted` (asked GitHub, cost the quota) and `not_modified`, `cached`, `fresh`, `coalesced`, `batched` (no request of the quota); `saved` is all but `counted`; `untasked` the counted requests of no task.
    `background_share` is the background lane's share of the hour's counted requests (`hub.github_budget_hour`: the executors' and the hub's own clients', ADR-1914 section 2a), while endpoints, callers and tasks name the executors' requests only.
    Defaults: `resource` `core`, `hours` 24, `top` 10; another value is `400 request_invalid` (read resource `platform.github_capacity_breakdown`; the agent tool's `github capacity --identity <id>` prints it)
- `POST /v1/device/github-budgets` (ADR-1914 addendum): a budget item may carry `calls:[{kind, endpoint, outcome, count}]` and `session_calls:[{session, count}]` - at most 400 and 200 in all budgets of the report together, otherwise `400 request_invalid` -, and the answer names `breakdown: true`, after which the executor sends them.

Every wait for a GitHub quota is a defect (ADR-1914): a budget report with held requests of any lane, a hold of the hub's own GitHub clients (`hub_meter`, ADR-1914 section 2a) and a `session_wait` with `cause: github_quota` that names a new end each write the audit row `github.quota_wait` and add to `hub.github_quota_wait`.
They raise the metric `agent_hub_github_quota_waits_total` and the rules `agent-hub-github-quota-wait` and, for `background`, `agent-hub-github-quota-wait-background`.
The hub's own clients' consumption appears in `GET /v1/platform/github-capacity` beside the executors' identities.

The event `issues` is stored as well (ADR-1035: the count of open issues of the repository overview).

### 4.18 Milestones **(new, ADR-1049; feature `milestones`)**

A milestone is a dated goal of an organization (optionally of one workgroup) with a responsible person, decided by
pull requests (link rows of `hub.pr_link`) and checklist items, with its tasks (`agent_hub.milestones`).
Every route:
browser, `org:member` on `{org}`, the finer rights of ADR-1049 §5 checked by the hub (read: `org:member` for an
organization's milestone, `wg:read` for a workgroup's; manager: `org:admin` or the responsible person, `wg:write` for a
workgroup's - create needs `org:admin`; contributor: `org:member`, `wg:write` for a workgroup's).
A milestone the caller
cannot read is `404 not_found`.
Every answer is `200`; the state, reasons and figures are computed by the hub at request
time (`agent_hub.milestones.state.evaluate`).
While the feature is off the routes do not exist.

- Method and path: `POST /v1/orgs/{org}/milestones`
  - Answer: `{id, wg_id?, responsible_id, target {day, time?, zone}, event}` → `{milestone}`: `event` the sealed `milestone.profile` (`ref` = `id`, scope of the milestone), stored in the same transaction; the due time is computed from the target (a local time that does not exist `400` at `/target/time`);
    the same ID with the same content answers the stored milestone, other content `409 id_conflict`; 500 open milestones of the organization `413 quota_exceeded` (scope `org`); audit `milestone.create`
- Method and path: `GET /v1/orgs/{org}/milestones`
  - Answer: `?state=open|ended&wg=&task=&limit=1..50&cursor=` → `{items:[milestone], counts {open, at_risk, overdue, live, ended, all}, next_cursor, profiles}` (`counts` within the filters, the same for both states and every page: the open ones by state, `live` all open ones, `ended` the reached and cancelled ones, `all` both; ADR-1049 §7);
    open ones by due time, ended ones by their last change, newest first; read log `read.milestones`
- Method and path: `GET /v1/orgs/{org}/milestones/{milestone}`
  - Answer: → `{milestone, prs, tasks, items, hidden {prs, tasks}, missing {prs, items}, profiles, item_texts}`; pull requests not merged first; what the caller cannot read only counted in `hidden`; read log `read.milestone`
- Method and path: `PUT /v1/orgs/{org}/milestones/{milestone}`
  - Answer: `{target?, responsible_id?, event?}` (at least one) → `{milestone}`; a manager; a reached or cancelled milestone takes only a new profile (`409 conflict`, reason `milestone_ended`); audit `milestone.edit`
- Method and path: `POST .../{milestone}/cancel`
  - Answer: `{}` → `{milestone}`; a manager; audit `milestone.cancel`
- Method and path: `POST .../{milestone}/prs`, `POST .../prs/{link}/end`
  - Answer: `{wg_id, epoch, tag}` → `{pr, created, milestone}` / `{}` → `{pr, milestone}`; a contributor; 100 live pull requests `413 quota_exceeded` (scope `object`); audit `milestone.pr_link` / `milestone.pr_unlink`
- Method and path: `POST .../{milestone}/tasks`, `POST .../tasks/{link}/end`
  - Answer: `{task_id}` → `{task, created, milestone}` / `{}` → `{task, milestone}`; a contributor with `task:read`; 100 live tasks; audit `milestone.task_link` / `milestone.task_unlink`
- Method and path: `POST .../{milestone}/items`, `PUT .../items/{item}/done`, `POST .../items/{item}/end`
  - Answer: `{id, event}` → `{item, milestone}` (`event` the sealed `milestone.item`); `{done}` → `{item, milestone}`; `{}` → `{item, milestone}`; a contributor; 50 live items; audit `milestone.item_add`, `milestone.item_done` / `milestone.item_undone`, `milestone.item_remove`

Nothing is deleted: an end sets `ended_at`, a tick taken back clears `done_at` (kept in `hub.row_history`).
Every write
evaluates the milestone, and the job `milestones.evaluate` (60 s) the open ones; a change of state is recorded once
(`hub.milestone_transition`, audit `milestone.state`) and a transition to `at_risk`, `overdue` or `reached` notifies the
responsible person (`milestone.<state>`, `ref` `<milestone>:<seq>`).

### 4.19 Repository overview **(new, ADR-1035; feature `repo_overview`)**

The watched repositories of an organization and the state the central executor kept of them (`agent_hub.repos`).
The device reader that wrote that state (`GET /v1/device/repo-overview`, `POST /v1/device/repo-overview/{watch}` and the device hint `repo_overview`) is removed (ADR-1137 §9); the stored rows stay (E-66) and nothing writes them any more.
While the feature is off the routes do not exist (`404`).
Names and pull request bodies are sealed under the workgroup
key (`04-crypto.md` §4.11c); the hub counts the clear states.

- Method and path: `GET /v1/orgs/{org}/repo-watches`
  - Auth, right: browser, `org:member`
  - Answer: `{watches:[{id, wg_id, epoch, sealed, added_by, added_at, read_at, read_error}], max}` the active entries of the workgroups the caller reads, oldest first (read resource `org.repo_watches`)
- Method and path: `POST /v1/orgs/{org}/repo-watches`
  - Auth, right: browser, `org:admin`
  - Answer: `{id, wg_id, epoch, sealed}` (the ID made by the client, the name bound to it) → `{id}`; a workgroup of another organization or an epoch the workgroup does not have `400 params_invalid`, beyond 50 active `quota_exceeded`, an ID that exists `409 id_conflict`; audit `repo_watch.add`; live frame `repo_overview`
- Method and path: `POST /v1/orgs/{org}/repo-watches/{id}/remove`
  - Auth, right: browser, `org:admin`
  - Answer: `{}` → `{id, removed:true}` (the row and everything read for it stay, E-66); an unknown or ended entry `404 not_found`; audit `repo_watch.remove`
- Method and path: `GET /v1/orgs/{org}/repo-overview?watch&pulls&release&since&after`
  - Auth, right: browser, `org:member`
  - Answer: `{repos:[{…watch, private, branches:{develop, staging, main}, blocked, counts:{open, draft, conflict, red, ready, superseded, open_issues}, pulls?}], totals, blocked}` of the workgroups the caller reads;
    `watch` one entry, `pulls=1` its current pull requests `{tag, state, class, draft, release, counted, ci, mergeable, review, epoch, sealed, changed_at, task}` (`release=1`: the release pull requests instead); `since=<time>` `{changes:[{id, watch_id, at, kind, from, to, branch | tag, epoch, sealed}], more}` (at most 1000, oldest by time and ID first;
    `more` true: the next page with `since` and `after` the time and ID of the last change, `after` only with `since`) (read resource `org.repo_overview`)

### 4.20 Pull requests of the core repositories **(new, ADR-1137)**

The state the hub keeps of the pull requests of the core repositories of `docs/a38.md`, in the clear (ADR-1137 sections 4 and 8; `agent_hub.pulls`).
No feature switch.
Each route is one statement over the columns written at write time, for a member of the organization; only the organization of `AGENT_HUB_CORE_REPOS_ORG` has rows, every other one answers empty.
The one exception is the filter `person` of `open-counts` and `open-list` (ADR-1516 section 6): it first reads the workgroups of the organization the caller reads by its own access (one statement, whatever their number; a support release widens nothing), then the person's tasks in them, and then the route's one statement.
Each read's duration goes into the histogram `agent_hub_pulls_read_seconds` (label `route`: `summary`, `pulls`, `pull`, `changes`, `ignores`, `open_counts`, `open_list`, `overview`, `open_history`) of the hub's textfile.
A malformed query value is `400 request_invalid` with its pointer; a malformed path value, an unknown organization, a non-member or an unknown pull request is `404 not_found`.
Every read is the caller's (ADR-1035 amendment 1): the pull requests the caller ignores (`/pulls/ignores` below) are left out of the summary's counts, of the list and of the feed (`ignored=0`, the default), and `ignored=1` lists only them; each pull request says whether the caller ignores it (`ignored`).

- Method and path: `GET /v1/orgs/{org}/pulls/summary`
  - Auth, right: browser, `org:member`
  - Answer: `{repos:[{id, repo, alias, github_id, private, default_branch, listed_at, read_at, read_error, reader:{state, reconcile_seconds, reset_at}, branches:[{name, head_sha, ci, ci_counts, read_at}], blocked, counts:{open, draft, conflict, red, merge_ready, superseded, release, open_issues}, ignored}], totals, blocked, ignored}` (read resource `org.pulls_summary`)
  - The listed core repositories in the order they were listed; `open` counts the counted open pull requests, `draft`, `conflict`, `red`, `superseded` the counted ones of that class, `merge_ready` the counted ones ready to merge, `release` the open release pull requests; `blocked` a red `develop` or `staging`.
  - Every count leaves out the open pull requests the caller ignores; `ignored` names how many open ones it left out, per repository and in total **(ADR-1035 amendment 1)**.
- Method and path: `GET /v1/orgs/{org}/pulls?repo&state&class&mergeable&merge_ready&release&author&task&ignored&after`
  - Auth, right: browser, `org:member`
  - Answer: `{pulls:[pull], more, next}` (read resource `org.pulls`)
  - A `pull` is `{id, repo, alias, number, title, author, draft, labels, state, base, head, head_sha, merged_by, created_at, updated_at, merged_at, closed_at, review_decision}`;
    with `{mergeable, mergeable_for, mergeable_current, mergeable_pending_since, ci, ci_counts, review1, review2, comments, comment}`;
    and `{class, counted, merge_ready, release, read_at, written_by, delivery_seq, task, ignored}`.
  - At most 1000 per page, newest repository row and number first; `more` true: the next page with `after` the ID `next`; an `after` that names no pull request of the organization is `400 request_invalid`.
  - `repo` an `owner/name` or an alias, `state` default `open`, `task=none` only those without a task; `task` is the responsible task of ADR-1137 §6 (`agent_hub.pulls.tasks.responsible_join`, in the route's one statement), `{id, number, state, last_activity_at, living, via, source, role}` (`via` `created`, `working`, `created_closed` or `title`), or null.
  - The release pull requests are listed only when asked for: `release=1` or `class=release` lists only them, without either none of them, and `release=0` leaves them out also with `class=release`.
  - `ignored=0` (the default) leaves out the pull requests the caller ignores, `ignored=1` lists only them - release or not, unless `release` or `class` says otherwise; each says `ignored` accordingly **(ADR-1035 amendment 1)**.
- Method and path: `GET /v1/orgs/{org}/pulls/changes?since&after&ignored`
  - Auth, right: browser, `org:member`
  - Answer: `{changes:[{id, repo, alias, number, at, kind, from, to, cause, delivery_seq}], more, next}` oldest by time and ID first, at most 1000 (read resource `org.pull_changes`)
  - `since` the changes after that time, `after` the changes after that change (its exact time and ID; `next` of the page before); both together, or an `after` that names no change of the organization, `400 request_invalid`.
  - The feed holds the changes of every repository of the organization, also of one no longer listed: its rows stay (E-66).
  - `ignored=0` (the default) leaves out the changes of the pull requests the caller ignores, `ignored=1` lists only theirs; filtered in the statement, so a page, `more` and `next` count only what the caller gets **(ADR-1035 amendment 1)**.
- Method and path: `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`
  - Auth, right: browser, `org:member`
  - Answer: the pull request as in the list, with `checks:[{kind, name, workflow, status, conclusion, github_id, started_at, completed_at, updated_at, heavy, read_at}]` of its head and `reviews:[{comment_id, run, head_sha, result, defects, author, at, read_at}]` (read resource `org.pull`); also a pull request the caller ignores (`ignored` true)
  - Field `decision` **(features `pull_decision_read` and `e93_agent_db_authority`; ADR-1869 part 1)**: only while both switches are on (with either off the answer has no `decision`), the stored decision of the pull request from `hub.core_pull_decision`, read by its key `(repo_id, number)` in the route's one statement.
    It is null when none is stored, else `{head_sha, assessed_sha, verdict, blockers, rule_version, assessed_at, facts_built_at, source_changed_at, on_head, covers}`.
    `verdict` is the stored word (`merge`, `person`, `wait`, `blocked`, `unknown`, `ended`), `blockers` every stored code in stored order.
    `on_head` is true only when `head_sha` is the `head_sha` of the same answer: it says only that the stored head is the answer's head, not how fresh the decision is; the job assesses at most 100 open pull requests per pass of 60 s, so a complete cycle can take several passes; `assessed_at` gives the time of the assessment.
    `covers` is always `pull_request_rules`: the decision covers the pull request's own rules and the hub-wide gates.
    A stored `merge` means that the pull request's own rules pass and no hub-wide gate is closed (ADR-1869 section 3), never that it can merge: the conditions of one merge request (its origin, the workgroup's kept constraints, grant, freeze, scope, pin) are not in it.
  - `reviews` holds the review comments only (rows of `hub.core_review` with a comment ID); a row whose source is a review record (pull request records) is served as a record, never in `reviews`.
  - While the switch `pull_records` is on (docs/platform/pull-request-records.md, "The Agent API") the answer adds
    `counts:{open_blockers, todos_left, contained_open_todos, agreement:{agreed, differed}}` and `head_records`: the
    review record of each run and the newest record of every other kind at the head (`pull_record`,
    `contracts/api/objects.json`); three rows by key and one statement of at most seven rows; `open_blockers` counts
    the merge blockers of those review records.
    The records are those of the `head_sha` of the same answer, the head the route's own read returned: a push that
    moves the head between the two reads never mixes the records of the new head into the answer of the old one.
- Method and path: `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/records?before` **(pull request records, switch `pull_records`)**
  - Auth, right: browser, `org:member`, members only also for a public repository (read resource `org.pull_records`; histogram label `records`)
  - Answer: `{records:[pull_record], next}` the records of the pull request, newest first, 50 a page; three rows by key and one range of `pull_record_by_pull`.
  - `before` is the `next` of the page before: `<time>,<id>` of its last record, any other form `400 request_invalid` at `/before`.
    The time has microseconds (`YYYY-MM-DDTHH:MM:SS.ffffffZ`), the exact stored time the range compares, so a record of the same millisecond is never skipped.
  - An unknown pull request, or one of another organization, is `404 not_found`.
  - With the switch off it answers as an unknown route.
- Method and path: `GET /v1/orgs/{org}/records/{record}/findings` **(pull request records, switch `pull_records`)**
  - Auth, right: browser, `org:member`, members only also for a public repository (read resource `org.pull_record_findings`; histogram label `findings`)
  - Answer: `{record, findings:[{record_id, position, class, harm, todo_id}]}` the record and its findings by position, at most 50; a record of another organization `404 not_found`; two rows by key and one range of the key of `hub.pull_finding`
  - With the switch off it answers as an unknown route.
- Method and path: `GET /v1/orgs/{org}/pulls/ignores` **(ADR-1035 amendment 1)**
  - Auth, right: browser, `org:member`
  - Answer: `{ignores:[{id, pull_id, repo, alias, number, title, state, created_at}], max}` the caller's own active rows of pull requests of the listed core repositories, oldest first, at most 500 (read resource `org.pull_ignores`)
- Method and path: `POST /v1/orgs/{org}/pulls/ignores` **(ADR-1035 amendment 1)**
  - Auth, right: browser, `org:member`
  - Answer: `{repo, number}` (`owner/name` in any case, or the alias) → `{id, pull_id, added}`; the same pull request again answers its active row with `added` false; a pull request that is none of a listed core repository of the organization `404 not_found`, beyond 500 active rows (every active row counts, also one of a repository no longer listed) `quota_exceeded`; audit `pull_ignore.add`
- Method and path: `POST /v1/orgs/{org}/pulls/ignores/{id}/remove` **(ADR-1035 amendment 1)**
  - Auth, right: browser, `org:member`, only the caller's own row
  - Answer: `{}` → `{id, pull_id, removed:true}` (the row stays, E-66); an unknown, ended or another person's row `404 not_found`; audit `pull_ignore.remove`
- Method and path: `GET /v1/orgs/{org}/pulls/open-counts` **(ADR-1516)**
  - Auth, right: browser, `org:member`
  - Answer: `{repos:[{repo, open}], total, uncounted}` per repository of the organization's overview setting, in its order, empty without a setting (read resource `org.pull_open_counts`; histogram label `open_counts`)
  - `open` is the number of pull requests GitHub lists as open (drafts, every author and base, with or without a task, also ignored ones) of the organization's own listed repository of that name; null while none is listed, its read never ran or failed, no reconciliation of it ever completed (`reconciled_at`, ADR-1490), or its newest read is older than 600 seconds.
  - So the first read, also after a read error before any reconciliation of it completed, counts only once every open pull request is written.
  - `total` is the sum of the counts that are not null, null while no repository has one; `uncounted` is the number of repositories whose count is null (the page's summary, owner decision of 2026-12-18, contract change `OPEN-PULLS-CALM`).
  - Query `person` (optional, a user ID; ADR-1516 section 6): every count, `total` and `uncounted` hold only the open pull requests whose responsible task lies in a workgroup the caller reads and whose responsible person is that person; a malformed ID is `400 request_invalid` at `/person`.
- Method and path: `GET /v1/orgs/{org}/pulls/open-list` **(ADR-1516 section 5)**
  - Auth, right: browser, `org:member`
  - Query: `repo` (`owner/name` of an entry of the organization's overview setting, any case; required), `after` (the number of the last pull request of the page before), `person` (optional, the filter of `open-counts`)
  - Answer: `{repo, open, pulls:[{number, title, author, draft, base, release, created_at, updated_at, ignored}], more, next}` (read resource `org.pull_open_list`; histogram label `open_list`)
  - `pulls` is one page of at most 50 of exactly the pull requests `open-counts` counts for that entry, newest number first; `next` is the `after` of the next page while `more`.
  - `open` is that count, null while no current read holds it (as for `open-counts`, also before the repository's first completed reconciliation), and then `pulls` is empty.
  - A repository the setting does not name is `404 not_found`; a malformed `repo` or `after` is `400 request_invalid` with its pointer.
  - The answer holds GitHub's facts and the caller's own `ignored` only: no task, workgroup or review.
- Method and path: `GET /v1/orgs/{org}/pulls/open-all` **(ADR-1516 section 10, feature `pulls_one_page`)**
  - Auth, right: browser, `org:member`; a route only while the feature `pulls_one_page` is on (contracts/changes/PULLS-EVERY-OPEN.md), off it does not exist.
  - Query, every one optional: `kind` `feature` (default) or `release`; `repo` an entry of the setting (`owner/name`, any case); `state` one of `draft`, `conflict`, `red`, `review`, `waiting`, `ready`; `person` a user ID or `none`; `age` `day`, `week` or `month`; `sort` `newest` (default), `oldest`, `changed` or `state`; `after` the `id` of the last pull request of the page before.
  - Answer: `{total, uncounted, pulls:[{id, repo, number, title, author, draft, base, release, created_at, updated_at, changed_at, state, blockers, task, task_hidden, person_id, next}], more, next}` (read resource `org.pull_open_all`; histogram label `open_all`).
  - `pulls` is one page of at most 50 of the open pull requests `open-counts` counts, the feature or the release ones (`kind`, the stored fact `release`), filtered and ordered as asked; `next` is the `after` of the next page while `more`.
  - `total` counts every pull request of the list with the same filters, from the same statement as the page; `uncounted` is the number of repositories of the setting without a current read, whose pull requests no row holds.
  - `state` is the first that holds of `draft`, `conflict`, `red`, `ready`, `review`, `waiting` (`agent_hub.pulls.every`); `sort=state` orders by `draft`, `conflict`, `red`, `review`, `waiting`, `ready`, then newest first.
  - `waiting` needs Review 1 and Review 2 on the head without defects, or Review 1 alone under the one-review waiver (the author is listed in the repository's `one_review_authors`, without case).
  - `blockers` names every stored fact that keeps the pull request from its merge: `draft`, `conflict`, `merge_state`, `checks_red`, `checks_running`, `checks_none`, `review1_missing`, `review1_defects`, `review2_missing`, `review2_defects`, `superseded`, `release`; under the one-review waiver never `review2_missing` or `review2_defects`.
  - `task` (`{id, number}`) and `person_id` are the responsible task and person of ADR-1516 section 6, only for a task in a workgroup the caller reads; `task_hidden` is true for a responsible task of another workgroup; `next` is `person`, `author`, `ci`, `merge` or `release`.
  - `next` is `ci` only for a `waiting` pull request whose checks still run, or whose checks passed while GitHub computes its merge state; a `waiting` one without any check names `person` or `author`.
  - `person` keeps the pull requests of that responsible person (the filter of `open-counts`), `none` those without a responsible task; `age` those open for longer than 24 hours, 7 days or 30 days.
  - While the feature `pulls_age_filter` is on, `age` takes `24h`, `3d` or `7d` instead (the age filter of the one page below, ADR-1516 section 11).
  - A repository the setting does not name is `404 not_found`; a malformed value is `400 request_invalid` with its pointer, as is an `after` that is no pull request of the organization.
- Method and path: `GET /v1/orgs/{org}/pulls/open-history?days=&person=` **(ADR-1516 section 8)**
  - Auth, right: browser, `org:member`
  - Query: `days` 1, 7 or 30 (default 30), else `400 request_invalid` at `/days`; `person` a person's ID or `mine` for the caller (the answer then names the caller's ID), absent for everyone, else `400 request_invalid` at `/person`.
  - Answer: `{slot_seconds, days, person, first_at, latest_at, points}` (read resource `org.pull_open_history`; histogram label `open_history`); `points` holds one `{at, open, state}` per slot of 1800 seconds from the later of the window's start and `first_at` up to the newest slot, at most 1,440.
  - `state` is `complete` with the count, `partial` (a count of the setting was missing) or `missing` (no snapshot), both with `open` null; the count is the snapshot's total, or with `person` the sum of that person's rows in the workgroups the caller reads (0 on a complete slot without one).
  - The points come from the hub's snapshots of the job `pulls.open_history` (`agent_hub.pulls.history`), taken from its activation on; no history is rebuilt and nothing is read from GitHub in the request.
  - Query `age` (`24h`, `3d`, `7d`; ADR-1516 section 11, only while the feature `pulls_age_filter` is on, contracts/changes/PULLS-AGE-FILTER.md): each complete point counts the pull requests that were open and older than the age at that slot.
  - With `age` the answer adds `age` and `age_since` (the first slot whose snapshot holds the figures by age, null while none does), and a complete snapshot from before those figures is `state` `absent` with `open` null.
- The age filter of the one page **(ADR-1516 section 11)**: while the feature `pulls_age_filter` is on, `open-counts`, `open-list`, `open-history` and the workgroup's `GET /v1/workgroups/{wg}/pr-links` (`state=open` or `state=obligation`, without `task`) take the query `age` (`24h`, `3d`, `7d`, else `400 request_invalid` at `/age`).
  - It keeps only the pull requests GitHub opened before the hub's time minus the bound, alone or with `person`; one opened exactly at the bound is not older.
  - The age of a sealed link is the one of the pull request its involvement rows name in the clear (`hub.core_pull_task`), else the link's own time.
  - Off, `age` is no parameter of these routes (`400 request_invalid` before the route runs).
  - `open-all` takes the same `age` (`24h`, `3d`, `7d`) while the switch is on, for its rows, its total and every page, and then refuses its own `day`, `week` and `month` at `/age`, so the list knows one age filter.
  - Off, `open-all` keeps its own `day`, `week` and `month` exactly as before and refuses `24h`, `3d` and `7d` at `/age`.
- Method and path: `GET /v1/orgs/{org}/pull-overview` **(ADR-1516)**
  - Auth, right: browser, `org:member`
  - Answer: `{repos, set_at}` the organization's ordered list of `owner/name` as stored, `[]` and null without a setting (read resource `org.pull_overview`; histogram label `overview`)
  - Also in the answer since ADR-1191 V51: `list_pending`, true while the reader's list lags the committed setting until a pass of the job `pulls.sync_overview` writes it, false once it follows, null for an organization whose setting feeds no reader's list (every one but `AGENT_HUB_CORE_REPOS_ORG`).
- Method and path: `PUT /v1/orgs/{org}/pull-overview` **(ADR-1516)**
  - Auth, right: browser, `org:admin`
  - Answer: `{repos}` the whole list → the answer of `GET`; more than 50 entries `400 request_invalid` (the request's shape); an entry that is no `owner/name` or names a repository an earlier one names (any case) `400 params_invalid` at its pointer `/repos/<index>`; an unchanged list writes nothing; audit `org.pull_overview` (`before_count`, `count`).
  - A change of the core organization's list no longer writes the reader's list (ADR-1191 V51): the job `pulls.sync_overview` writes it within a second, and the answer's `list_pending` says whether it still lags.
  - A repository the change removes is out of the authorized scope, the reader's reads and the webhook hand-off at the commit (ADR-1516 section 2); every change sends the frame `pulls` of the organization after the commit.
  - The save waits for no lock another transaction holds (ADR-1191 V51), for this route only.
  - Its audit row `org.pull_overview` and the write log's first row of a key of this route (`request.write`, `request.refused`) are appended at once while the global audit lock is free, else committed to `hub.audit_read_wait` before the answer leaves and appended by the read log's sweeper.
- Method and path: `GET /v1/orgs/{org}/pr-intents` **(ADR-1661, only while the switch `hub_pr_orchestration` is on)**
  - Auth, right: browser, `org:member`; a non-member or an unknown organization `404 not_found`
  - Answer: `{intents:[{id, repo, number, head_sha, kind, mode, detail, recorded_at, outcome}], summary:{kinds, modes}, cut}` (read resource `org.pr_intents`)
  - The organization's newest 200 intents of the hub's pull request orchestration (`hub.core_pull_intent`, `agent_hub.prflow.view`), newest first; `cut` is true when older ones were left out (they stay, E-66).
  - `repo` is `owner/name` (null while the hub holds no name for the row), `detail` only the planner's codes (`cycle`, `description`, `needs_person`, `reason`, `route`), never a text (KONZEPT E-67).
  - `outcome` is the outcome of the intent's run (`hub.core_pull_intent_run`): `done`, `stale`, `failed` or `refused:<code>`, `claimed` while the run has only its claim, null for an intent that never ran (every `shadow` one).
  - `summary` counts the listed intents per kind and per mode.
  - One statement after the right's check, along the index `core_pull_intent_org_recorded` (hub-call inventory [M57](../hub-call-inventory/M57.md)).

### 4.21 Deploy targets and their sealed mailbox **(new, ADR-849 sections 3 and 4)**

A deploy target belongs to a workgroup and holds no credential and no access to any target (`agent_hub.deploy.targets`, `hub.deploy_target`).
In plaintext the hub keeps only the device's Ed25519 signing key as one `ssh-ed25519` line (`device_sig`), the device's and the reader's X25519 keys (`device_kem`, `reader_kem`, b64u of 32 bytes) and the people to ask (`ask`, at most 20 members who read the workgroup through their own access).
Label, repository, environment, branch, gate target and the reader's private key are a record sealed under the workgroup key (04-crypto.md section 4.4b), which the hub checks for its form and its author's signature and never opens.
The mailbox of a target is append-only (`hub.deploy_entry`): sealed entries of ADR-849 section 3.4 with a `seq` per target (1, 2, 3 … without gaps), which the hub checks without opening (`agent_hub.deploy.entries`).
A `target` is `{id, wg, device_sig, device_kem, reader_kem, ask, version, record:{header, ct, sig}, created_by, created_at, updated_by, updated_at, retired_at}`.

- Endpoint: `POST /v1/workgroups/{wg}/deploy-targets`
  - Auth, right: browser, `wg:write` (an agent paired to a session is refused, ADR-1750 G1)
  - Request → Response: `{record, device_sig, device_kem, reader_kem, ask}` → `{id}`; `record.header` is `{v:1, alg:"A256GCM-HKDF", id, wg, epoch, author, ts, salt, nonce}`, its `id` the target's ID, its `wg` the path's, its `author` the caller (or the caller's own-identity agent) whose identity key verifies `sig`, its `epoch` the workgroup key's current one (`400 epoch_stale`)
  - The same request again answers the same `{id}`; another target with that ID is `409 id_conflict`; a malformed key or a person who does not read the workgroup is `400 request_invalid` with its pointer
- Endpoint: `GET /v1/workgroups/{wg}/deploy-targets?before&limit`
  - Auth, right: browser, `wg:read` (read resource `workgroup.deploy_targets`)
  - Request → Response: → `{targets:[target], more}`, newest first, retired ones included; `limit` 1 to 50 (default 20), `before` the ID of the last target of the previous page
- Endpoint: `GET /v1/deploy-targets/{id}`
  - Auth, right: browser, `wg:read` of the target's workgroup (read resource `deploy_target`)
  - Request → Response: → `{target}`, also a retired one
- Endpoint: `PUT /v1/deploy-targets/{id}/ask`
  - Auth, right: browser, `wg:write`
  - Request → Response: `{ask, expected_version}` → `{version}`; a new version of the row, the old value kept (E-66); another `expected_version` is `409 version_conflict` with `detail.expected`, a repeat of the last change answers its version
- Endpoint: `POST /v1/deploy-targets/{id}/retire`
  - Auth, right: browser, `wg:write`
  - Request → Response: `{}` → `{}`; sets `retired_at`, changes nothing else and deletes nothing; a retired target accepts no entry and no change (`404 not_found`), its entries stay readable for members
- Endpoint: `GET /v1/deploy-targets/{id}/entries?after&limit`
  - Auth, right: `anon_or_browser`: the device (an unsigned request with the device headers below) or a member who reads the workgroup (read resource `deploy_target.entries`)
  - Request → Response: → `{entries:[{entry, received, seq}], more, next}`, the entries with `seq > after` in ascending order, `after` from 0 (default 0), `limit` 1 to 50 (default 20); `next` the highest `seq` returned or `after`
- Endpoint: `POST /v1/deploy-targets/{id}/proposals` and `PUT /v1/deploy-targets/{id}/status`
  - Auth, right: `anon`, the device alone (no session of the hub; a signed request is `401 signature_missing`)
  - Request → Response: one entry of the kind `proposal` or `status` → `201 {seq}`, the repeat of a stored entry (same `id`, same canonical bytes) `200 {seq}`, the same `id` with other bytes `409 event_conflict`
- Endpoint: `POST /v1/deploy-targets/{id}/signatures`
  - Auth, right: browser, `wg:read` (an agent paired to a session is refused, ADR-1750 G1)
  - Request → Response: one entry of the kind `signature` (boxes `device` and `reader`) → `201 {seq}` or `200 {seq}` as above

The hub's checks of an entry are those of ADR-849 section 3.4 (`agent_hub.deploy.mailbox.check_entry`): exact key sets, formats, the endpoint's kind and the path's target.
It also checks exactly the boxes of the kind, each of at least 48 bytes, and for a proposal a `meta.not_after` after the hub's time and at most 24 hours and 5 minutes ahead (`400 header_invalid`).
A string outside printable ASCII is `400 non_ascii`, a body above 65536 bytes `413 size_exceeded`.

Device authentication (ADR-849 section 3.6) uses the headers `X-Deploy-Time`, `X-Deploy-Nonce` and `X-Deploy-Signature`, checked in this order:

- present (`401 signature_missing`), and they and the request line have their forms (`400 header_invalid`);
- the target exists and is not retired (`404 not_found`);
- at most 300 seconds from the hub's time (`401 time_skew`);
- the signature in `dfx-deploy-hub` with the target's device key over the text rebuilt from the request as received (`401 signature_invalid`);
- the nonce was not used for the target within 600 seconds (`401 nonce_replayed`), kept in `hub.request_nonce` under `deploy-target.<target>`.

The device's requests are unsigned for the hub's gate, so the anonymous limit of their source (30 per minute) applies before them.

Rate limits per target, counted only after the authentication: entry reads 60 per minute, proposals 30 per hour, status 120 per hour, signatures 30 per hour and person (`429 rate_limited` with `Retry-After`).

Audit (ADR-849 section 8): `deploy.target {target, wg, action: created|people_changed|retired, by}`, `deploy.entry {target, seq, kind, request, fingerprint?, by}`, `deploy.auth_refused {target, reason}` and the three reads.
In `deploy.entry`, `by` is the person of a signature or `device`, and `request` of a status is its `meta.deployed`; `deploy.auth_refused` is written at most once per target and minute.
In `deploy.target`, `by` is the person also when the person's own-identity agent wrote, whose ID is the row's `agent_id`.
A `deploy.entry` row of the device has the actor kind `anonymous`, a signature's row the actor kind `user`; an idempotent repeat of an entry writes no `deploy.entry` row, and the write log's `request.write` (`agent_hub.http.writelog`, ADR-063) is its audit.
`deploy.auth_refused` names only the refusals after the target is known and active: `time_skew`, `signature_invalid` and `nonce_replayed`.
A device request without its headers, with a malformed header or request line, or for an unknown or retired target writes no `deploy.auth_refused` row, nor does a refusal within the minute after one.
Besides these rows the routes are audited like every route: a write by the write log of ADR-063 §1 (`request.write`, `request.refused` when the route committed no row of the outcome; refusals before a principal is known and the source's `429` not), and a member's read that reached the route by its read row.
The read rows are `read.workgroup.deploy_targets`, `read.deploy_target` and `read.deploy_target.entries`, each with the result of the answer.
The device's requests are anonymous, so its reads leave no read row.
No `deploy.*` audit row holds a text, a signature, a label or a repository.

Not built yet (ADR-849 steps 6 to 8): the approval page `/deploy/<target>/<request ID>`, the agent tool's `deploy pending` and `deploy sign`, and the attention record of an open request with its notification `deploy.attention`.
Until they are, the hub keeps no attention record for a deploy request and sends no notification of one; a signature reaches the mailbox through `POST /v1/deploy-targets/{id}/signatures` from the web client's release approval of ADR-1821.

## 5. Browser live channel

`GET /v1/stream` (signed, read with `fetch` streaming; `Accept: text/event-stream`).
The stream stays open, so it is an open call under rule [E-87](../KONZEPT.md#e-87) until the owner decides ([ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) sections 5 and 6).
Query: `org=<id>` (one
active org), optional `terminal=<session_id>` (repeatable, max 3), `browser=<session_id>` (repeatable, max 3, with `browser_kbps=100…10000`, default 1000; KOR-44, `13-work-vm.md` §13.6), `cursors=<scope_id>:<seq>,…`, `monitoring=1` (adds `metrics` frames).
Response frames
`event: <type>\ndata: <json>\n\n`; heartbeat comment every 15 s. A user holds at most 32 open streams in one hub
process (over all their keys); a further one is refused with `429 rate_limited` and `Retry-After: 15` (a stream whose
client closed its connection ends by its next heartbeat; one whose connection was lost without a close keeps its place
until the transport gives the connection up, and the client's backoff covers that time).
The bound protects the hub
from a runaway client and is no quota of tabs: the tabs of one browser profile share one stream per query
(`06-web.md` §12.5), so a person's clients - about 8 (two browser profiles, a second browser, phone, tablet, native
app, command line, a local orchestrator), each with up to 3 queries at once (the org view, watched browsers,
monitoring) - stay below it with room for the overlap of a hand-over (the bound was 8 until 2026-12-12: one person with
several windows and a second browser reached it, and the next tab was refused).
A refused client waits the
`Retry-After` (15 s when it is missing or invalid) and says why (`06-web.md` §12.5).

- Frame: `hello`
  - Data: `{stream_id,heads:{scope_id:seq},hub_time}`
- Frame: `event`
  - Data: `{scope_id,scope_seq,event}` – every event in readable scopes of the org except the watched kinds `session.terminal` and `browser.action`
- Frame: `terminal`
  - Data: `{scope_id,scope_seq,event}` – `session.terminal` of watched sessions
- Frame: `browser_action`
  - Data: `{scope_id,scope_seq,event}` – `browser.action` of sessions watched with `browser=` (KOR-44)
- Frame: `browser_live`
  - Data: `{session_id,frame}` – the latest live frame of a session watched with `browser=` (`04-crypto.md` §4.13; never stored beyond the latest)
- Frame: `task`
  - Data: task row after a change
- Frame: `session`
  - Data: session row + newest transition; after a `usage` item also the session's counter (`usage`) and the task's new `task_usage` (§4.6), computed once per item, so no client reads the totals again; the frame of a newly created main session also carries `task_usage` (its context share is not known yet, so no client keeps the former main session's)
- Frame: `operation`
  - Data: operation row after a change
- Frame: `log`
  - Data: `{org_id,head}`
- Frame: `wraps`
  - Data: `{}` (new wraps for me; pull `GET /v1/wraps`)
- Frame: `notification`
  - Data: notification row (with `detail` and `target`, §4.9) and `unread`, the recipient's unread count
- Frame: `device_response`
  - Data: `{request_id,seq}`
- Frame: `metrics`
  - Data: latest samples of visible entities, each with the hub's `net_rx_rate`/`net_tx_rate`, shares and `stale_at` (every 15 s, only while `monitoring=1` query flag is set)
- Frame: `attention`
  - Data: `attention_row` after a change (KOR-39, §4.6.0), only to readers of the task's workgroup
- Frame: `repo_overview`
  - Data: `{org_id, wg_id}`: the repository overview of the workgroup changed (ADR-1035, §4.19), only to readers of the workgroup; the page reads the overview again
- Frame: `pulls`
  - Data: `{org_id}`: the hub's pull reader wrote a change of the stored pull requests of the organization's core repositories, their checks, reviews, branches or reader state (ADR-1137 sections 3 and 7), to the browsers of the organization; content-free, the client reads the pull requests again
    The registration of a review record (check H3f of `POST /v1/device/operations`) sends it as well, after its commit, while the switch `records_decide` is on and the record changed the pull request's review columns (`agent_hub.operations.review_records`).
- Frame: `pr_watch`
  - Data: `{wg_id, epoch, tag, watch, untold}` after a device's watch report changed what a reader is shown of a link (a first report, another state or conflict, a state no longer current read again, or another `untold`: a session told, another reason; ADR-608, contracts/changes/PR-LIST-OPEN.md), and from the job `contexts.pr_watch_untold` for each link it audits past the bound;
    `watch` and `untold` as `GET /v1/workgroups/{wg}/pr-links` serves them (a client sets or clears both from the frame); only to readers of the link's workgroup.
    The job `contexts.pr_watch_outcomes` sends it as well, after its commit, for each closed task's link whose watch row it wrote from the hub's reader (`watch.reader_ended`, ADR-608 amendment of 2026-12-22), with `untold` null.
- Frame: `direct_message`
  - Data: `{org, id, with}` – a new direct message of the conversation with `with` (ADR-1050 C6), to the sender's and the recipient's user channel; content-free, the client reads the conversation again
- Frame: `resync`
  - Data: `{reason}` – client MUST re-pull with its cursors (sent after a buffer overflow or hub restart)

Delivery: at-least-once; the client de-duplicates by `(scope_id, scope_seq)`.
On connect the hub replays events
after the given cursors (max 1000 per scope; beyond that `resync`).
Gap detection: a frame with `scope_seq >
cursor + 1` makes the client pull the gap with `GET /v1/scopes/{scope_id}/events`.
Latency target hub
receive → browser frame: p95 < 300 ms on LAN.
This target is a percentile above 100 ms and is open as a place under rule [E-87](../KONZEPT.md#e-87) until the owner decides or its repair is merged ([ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) sections 6 and 9).

## 6. Device API (signed by the device key)

### 6.1 Endpoints

- Endpoint: `POST /v1/device/enroll`
  - Right: signature by the key in the body (proof of possession) + invite proof
  - Request → Response: `{device_id,kind:"org"|"platform",invite_id,pub:{kem,sig},entry?` (org: `accept` entry with `sig`+`inv_sig`)`,enroll_sig?,inv_sig?` (platform)`,agent_version,os,arch,capacity}` → `{state:"active"|"pending_certification",org_id?}`
- Endpoint: `GET /v1/device/state`
  - Right: device:any
  - Request → Response: pending device → `{state:"pending_certification",hub_time}`; active device → desired state: `{state:"active",last_origin_seq,orgs:[{org_id,log_head}],assigned:[{org_id,wg_id}],sessions:[{session_id,task_id,org_id,wg_id,state,parent_session_id,depth,owner_id,model_access_pref,model_id_pref,model_required?` (the model a child's `subagent.request` asked for,
    or the hub chose for it - the executor model of a subagent of an orchestrator task at any depth whose request named no model (`session.requested_model`, ADR-818 §5, ADR-1012 §4) -,
    else, for a child that took it, the model of its owner's setting for subagents, before the task's model (`session.subagent_setting_model`, ADR-1032 §2 and §5; such a child is listed no binding of its parent),
    else the task's model when one is chosen for the task, as `model_id_pref`;
    with `model_required: true` - a required model the session runs on only where the catalog allows it - only for a model a person chose (the request's `model_id`, the model of the owner's setting for subagents or a person's model of the task)
    and for the base's `review2_model` the hub put in place of a request's preferred Review 2 model it cannot use (ADR-1882 amendment of 2026-12-23: kept as `session.requested_model`, required like the request's own, and the child's runner runs it, ADR-818 §5 amendment of 2026-12-23),
    never for the executor model or a role model the hub chose (a preference, `access.REQUIRED_MODEL`, ADR-1012 §4);
    else, for a child whose parent runs on another device, the model its parent runs on, not required (ADR-631 §7); else the owner's default;
    KONZEPT E-65, ADR-641 §2)`,binding?:{family,model_id}` (ADR-791: the provider family `claude`|`openrouter` and the model the session is bound to for its lifetime, set by the hub with its first order of a model access that a runner carries out (ADR-818 §11:
    the hub decides only inside the bound family and for the bound model, and a child session nobody chose a model for takes its parent's binding), else by its first transition that reported a model access, else that of the session it continues after a device failure or a failed attempt, `failover_of`,
    else - for a child whose parent runs on another device and for which neither a person chose the task's model (a role model of ADR-1012 §4 counts as none)
    nor its `subagent.request` (`requested_model`, ADR-818 §5) nor its owner's setting for subagents (ADR-1032) named a model - its parent's binding (ADR-791 §2;
    the child's device still drops a listed binding for a child whose `subagent.request` named a `model_id`, also one to that model, as its safeguard);
    the runner serves it only from that family and on that model, whatever the preferences say)`,resume_from?,context?:{object_id,session_id,created_at,size,family?},context_refused?:{object_id,reason?},overflowed_sessions?,vm_id_pref?,vm_new_allowed?` (no longer sent,
    ADR-075 addendum 2)`,vm_dedicated?,vm_cpus` (the size of the workgroup's session VM in packages, `session_vm_cpus` of §4.5;
    a new workgroup VM gets exactly that many cores, a running one keeps its size until it is replaced, ADR-1085 D5)`,vm_class` (the class of the device, M6 or M5;
    a new VM gets the RAM and disk per core of it, and the answer names it once more at its top, §4.11)`,task_closed?,orchestrator_kept?,rest_at_limit?,logs_read?,interrupt_at?,github_identity,task_github_identity,access?` (the **access order** of the session, KONZEPT E-73, ADR-818 §5:
    the model access the hub decided for it - `{seq,kind:"subscription"|"api_key"|"platform"|null,source?:"own"|"shared"|"file",subscription_id?,file?,wait:{until,dfx_choice}|null,cause:{trigger,reason,former?:{access,why,until}}}`; `seq` grows with every new order of the session;
    `cause.former` - only for a session that ran on an access before - names that access (`subscription`, `api_key`, `operator`, `platform`), why the session leaves it (`why`: `exhausted`, `removed`, `unusable`, `released`, `model`) and, only with `exhausted`, until when it is used up (`until`, else null): the fields the runner renders the continuation sentence from (ADR-081 §5);
    `source` names the access of that kind - `own` the owner's own record, `shared` the further subscription `subscription_id`, `file` the token file `file` of this device; none for `platform` and without a kind; `kind` null: the session gets no access, `cause.reason` says why;
    `wait`: nothing the session may use is free, a main session with a kind starts on that access and waits until `wait.until`.
    With `cause.reason` `urgency_hold` (ADR-1148 §4) the urgency rule holds the main session on the organization's subscription the order names: `wait.until` is then the time of the hub's next look, not a release, `dfx_choice` is false, and the runner carries it out like every wait.
    A hold begins and ends only in a decision of the hub after every answer (ADR-1148 §4 point 4): a request or device call that makes it due leaves it to the notification worker, so it begins or ends up to that worker's delay after the request, at the latest at the next pass of the periodic review (60 s).
    `wait.until` is the release plus an offset of the session's own of up to 120 s (ADR-818 §6, "Amendment 2026-12-15"), or for an access whose release nobody knows the time of its next try plus that offset.
    The next look of a hold by urgency (ADR-1148) carries the same offset.
    `cause.trigger` `urgency` names a decision the hub made again because the task's urgency changed (`PUT /v1/tasks/{task}/fields`, while the switch `urgency_quota_pause` is on).
    The request only records the change (signal `urgency.changed`), and the hub decides right after the answer on its notification worker (`agent_hub.urgency.signals`, ADR-1191 §4).
    When that decision moves a session to another access, the notification `model.switched` of the task's owner is published after its commit.
    Only that decision, for a raise, ends a hold at once when the figure reaches the new urgency's threshold; every other decision ends it by the figure after the minimum hold of 15 minutes (ADR-1148 §3).
    A runner that announced the feature `model.access_order` provisions exactly the ordered access after its own check, never another one, and reports a refused order as `access_refused`; without the field - a session the hub has not decided for, a hub with `subscriptions.api` below 6 - such a runner starts and resumes the session on no model access, and it fails with `access_order_missing`.
    An order made for such a runner is a placement that counts for the next choice; an order for an older runner, which reads past the field and still chooses itself, is recorded as not applied.
    A new order is announced with the hint `reconcile`)`}],pending_prompts:[{task_id,session_id,scope_id,scope_seq,event_id}],delivered_prompt_event_ids:{session_id:[event_id]}` (last 100 per active session; `pending_prompts` withheld from a device below the minimum runner version, §4.6.5)`,requests:[{request_id}],pings:[{ping_id,session_id,kind,level,ref,created_at}]` (undelivered rows of
    `session_ping`)`,credentials_changed:[owner_id],rotation_pending:[…],github_defaults:[{scope,scope_id,identity_id}],github_enablement:[{identity_id,wg_id}],quota_poll_owners:[owner_id],platform_budget:{usd_per_org_day,spent_today_by_org}|null,model_fallback:{api:5},dfx_keys?:{requests:[{request_id,org_id,device_id,device_kem,headroom_usd}],keys:[{key_ref,org_id,device_id,headroom_usd,disabled,revoke}]},dfx_key_held?:[{org_id,key_ref,envelope,issuer_device_id}],prompt_queue?:{via_agent:[event_id],withdrawn:[event_id]},restore_reports?:true,contexts?:{api,max_object_bytes,log_max_object_bytes,exclude?},hub_time}`;
    `contexts`: the hub's limit of one checkpoint (`log_max_object_bytes` is still sent for older runners and bounds nothing since 2026-12-12, ADR-080 addendum of 2026-12-12), its rule of what a checkpoint leaves out (`exclude`, ADR-072 addendum 2026-12-12: the hub stores no pictures;
    the runner passes it on with every export order to a guest with `CHECKPOINT-EXCLUDE` and orders none without it), and the sign that it takes `size` with a chunk upload and refuses an object declared above its limit at the first chunk (ADR-111, addendum "a refused checkpoint stores nothing"; a runner sends `size` only to a hub that sends it); `contexts.api` 1: the limits and `size` alone;
    2 (ADR-072 addendum 2026-12-12): the hub also takes a checkpoint without workspace in `session.context_restored` - `workspace` `git` or `git_unsaved` with `unsaved` (the number of files git did not hold, null when not counted) - and stores `context_reason` `workspace_from_git` or `workspace_unsaved`;
    a runner names those only to a hub with `api` 2 or more and reports `full` or `partial` without `unsaved` to an older one); `context_refused` (instead of `context`, §4.6.3):
    the checkpoint a main session must not restore because a start from it failed, or - `reason: "model_family"`, ADR-791 - because its conversation crossed provider families, or - `reason: "context_overflow"`, ADR-064 §1a - because its own session failed `context_overflow` (the runner starts a new conversation, emergency path `context_overflow`);
    `overflowed_sessions` (ADR-064 §1a, main sessions only, whatever is offered or refused): the task's sessions that failed `context_overflow`, none of whose checkpoints the runner restores, cached ones included;
    `context.family` (ADR-791): the provider family of the checkpoint's conversation, so the runner starts a new conversation (`model_family_changed`) when the restoring session is bound to the other family; `restore_reports: true`: this hub reads `restored_object` of a failed `session_transition` (outbox object below), and a runner sends that field only to a hub that sends this one;
    `prompt_queue` (KOR-46, §4.6.4): pending prompts of this device's sessions received from the author's agent and those whose withdrawal is requested - its presence tells the runner that the hub takes `triggered_by` and `session.prompt_withdrawn`;
    ADR-081 (KOR-50): `sessions[]` also carry `fallback:{own_to_dfx,operator_to_platform}` (the owner's settings) and `model_consent` (the task's consent); `dfx_keys` only for the elected issuer, `dfx_key_held` only for an org device (one per organization it serves);
    a runner sends the items and fields of ADR-081 only to a hub whose state carries `model_fallback.api >= 1` and the cause `renewed` of `session.model_switched` (HOT-26) only with `model_fallback.api >= 2` and the cause `github_quota` of `session_wait` (HOT-52) only with `model_fallback.api >= 3` and its cause `model_retry` (FIX-02 amendment 2026-12-11) only with `model_fallback.api >= 4`;
    a runner sends `record_version` of a `401`, `403` or `402` in `access_observation` (ADR-818 §6 amendment 2026-12-14) only with `model_fallback.api >= 5`;
    `quota_poll_owners` = subscription owners whose quota this device polls (the eligible online device with the smallest ID; among the central executors that take the measurement only, for every owner one of them is eligible for, §4.16a, ADR-538 step P2).
    After a local store wipe the runner continues its outbox at `last_origin_seq + 1` and never re-delivers the prompts in `delivered_prompt_event_ids`.
    `resume_from` and `context` only on main sessions (§4.6.3).
    `task_closed: true` while the session's task is closed (KOR-43: the runner deletes the task's work VMs at once).
    `orchestrator_kept: true` on the main session of a hosted orchestrator's task (ADR-320 §4: a suspend keeps its orchestrator, so the runner's golden switch may pause it to move its VM; since 2026-12-19 the runner also starts it without a lifetime, `limits.runtime_unbounded` of §7.1).
    `rest_at_limit: true` on every other main session (task 01a29fc0): the hub's order that the session rests `suspended`, as after the idle suspend, when its unit's `RuntimeMaxSec` ends it between turns; the runner passes it as `limits.rest_at_limit` of §7.1.
    `agent_program` while the session's task is pinned to a combination (ADR-1027 §6, §4.6.8): the program every start and resume of the session names to the guest, which runs exactly it or refuses;
    `logs_read: true` once `hub.log_query` holds an attempt of the session's task with outcome `ok` or none yet (LOKI-01, ADR-775 §3): the hub orders no model access outside the permitted one for a session of that task (ADR-818), and the runner's check refuses such an order (`access_refused` `logs_read`);
    the record is never deleted, so the mark outlives the task's close, the runner's wipe of a closed task and a move to another device.
    ADR-087 (KOR-58, §4.6.5): `failover_seconds` (the hub's deadline) and `failovers:[{session_id,from_session,cancelled_runs}]` (this device's live main sessions that continue a session of a failed device, or the hub's attempt after a failure of its own that repeats the interrupted instruction of `from_session`, also through a chain of attempts that delivered nothing (ADR-371);
    never the successor of a start the hub ended `model_outdated` - no device failed and that start ran no agent, ADR-641 §2 as amended - unless that start itself continued an earlier session: its successor takes over the start's marks and is listed with `from_session` = that session: the accepted instruction of `from_session` is handed over once more;
    when `from_session` is the session it continues, no wait for its final checkpoint and the failover notice); such a session's `context` is the checkpoint pinned at the move while it is complete.
    Never listed either: the successor of a resting session the hub ended `runner_not_updated` (§4.6.5), which accepted no instruction to hand over.
    GitHub identities (KOR-47, ADR-078 §3): `github_identity` = the session's own, `task_github_identity` = the task's, `github_defaults` = the defaults of the organizations and workgroups the device is assigned to; `github_enablement` = the workgroups among them each company record is enabled for (ADR-113; a runner keeps the rule of ADR-078 while a hub never sent it);
    `credentials_changed` also names organizations whose company records changed.
    Only a central executor that takes the measurement and is the owner's polling device reports `quota.family` of `subscriptions` level 8 below (`agent_hub.usage.polling.reads_family`; decision of 2026-12-22, variant B, ADR-1027 §2);
    from any other device, and so from every device that provides VMs, the hub refuses it `403 forbidden` and keeps nothing, ends no limit and decides nothing again (`agent_hub.usage.binding.family_refused`);
    without a central executor no device reports it, and the hub keeps no quota limit of that login.
    `subscriptions:{api:8,shared:[{subscription_id,owner_id,orgs}]}` (KOR-69, ADR-090): the hub accepts `quota.subscription_id` and the subscription endpoints of this section (api 1), `usage.subscription_id` (2, ADR-103), `quota.account_ref` (3, HOT-39) and `quota.need` (4, SUB-NEED, 05-runner.md §10.6a: what a subscription needs, `{cause,blocker}`, on either form of `quota`;
    a report without it clears the stored need), every row of `shared` carries `orgs` (5, ADR-788), and the hub decides the model access of every session (6, ADR-818 §5: `sessions[].access`, `child_access` of a registration answer; it accepts the outbox items `access_observation` and `access_refused` and `child_model` of a registration),
    and it accepts the renewal of the second agent program's subscription login without a request (7, the owner decision of 2026-12-14: `renewal: true` of `PUT /v1/device/credentials/{owner}/openai_subscription` below), so a runner renews such a login only towards a hub of level 7;
    and it accepts `quota.family` (8: a reading of the owner's own `openai_subscription` login - the owner also an organization that holds the record, ADR-1882 as amended on 2026-12-21 - without `subscription_id`, `account_ref`, `limited` and `need`, kept with that record in `subscription_quota` and read under `own:openai:<owner>`, 05-runner.md §10.6),
    so a runner reads that login's quota only towards a hub of level 8;
    levels 7 and 8 belong to the feature `multi_agent`: while it is off the hub announces `api` 6 (`agent_hub.subscriptions.device_state.api_of`) and everything of the levels 1 to 6 stays;
    while it is off the hub also drops a `quota` item with `family` like an item it ignores (acknowledged, nothing stored; `agent_hub.usage.outbox`);
    `shared` names the further subscriptions the one rule of the list `GET /v1/me/subscriptions` and of the placement releases for an organization the device is assigned in (ADR-788, `shared.released_in`:
    their mirrored use names such an organization their owner is an active member of, or - for a platform device - the operator's pool while their owner holds the platform role `operator` and the verified platform log grants it to such an organization) and whose owner's `CK` the device holds, each with `orgs`, those organizations,
    sorted (the runner uses it only for a session of one of them whose organization the sealed use allows as well); `api` 3 and `duplicates:[owner_id]` (HOT-39, ADR-081 §8):
    the hub accepts `quota.account_ref`, and `duplicates` names the owners whose `CK` the device holds and whose own subscription is an account that already is a subscription of one of their organizations (since ADR-818 the hub leaves that own subscription out of its decision;
    a runner that obeys access orders no longer reads the list, a runner before it skips that own subscription in its selection).; `vm_switch:[vm_id]` – the device's live workgroup VMs a member asked to switch to the newest golden now, oldest request first, until the VM is current or deleted; always present, so the runner knows the hub reads `upgrade`/`replaced_by` of `vm_state` (ADR-093 §5);
    `vm_switch_at:{vm_id:time}` – the time of each request; `vm_upgrade_version` (always 2) – the hub also reads the hold reason `checkpoint_impossible` and the hold field `checkpoint_at` (a runner reports `checkpoint_missing` without `checkpoint_at` to a hub without it; ADR-093 addendum HOT-24).
    `subscriptions.admin_private` (ADR-1907) is the constant true, named only while the switch `admin_private_accesses` is on.
    While it is named, the runner and the central relay admit an order of a session of an admin's private organization on a subscription the row releases for an organization its owner is an active admin of in their verified logs, while the sealed use allows that organization (`agent_runner.model.hosted.admin_orgs`).
    Absent (the switch off, or an older hub), they check as before.
    ADR-631 (a task moves off a device short of room, §4.6.2–§4.6.5; moves, release requests and children placed on another device always, no gate since ADR-1284;
    `parent_elsewhere`, `child_prompts`, `jobs` and `remote_children` list no child while no child was ever placed elsewhere): `outside_claims:{api:1}` (LOKI-02, ADR-775 §3) – sent while the hub holds a login at the log store:
    the device claims every start or resume of a session on an ordered access outside the permitted one at `POST /v1/device/loki/claim` first; absent otherwise.
    `capacity_move:{api:1}` – the hub accepts the outbox items `session_release` and `child_prompt`, `jobs` of a `session_transition`, the reason `device_short` (no object kind `workspace`, no `workspace_copy` and no `/v1/device/ci-handovers` since the ADR-631 addendum of 2026-12-12: no test run or CI check is handed to another device),
    and the runner sends them only to such a hub (`session_release` and the reason `device_short` also to a hub that sends `queue_move`); every hub of ADR-1284 sends it (the former switch `AGENT_HUB_CAPACITY_MOVE` is gone);
    `queue_move:{api:1}` (ADR-953) - sent by every hub: it accepts `session_release` and the reason `device_short` and asks for the release of a task whose work VM start is stuck; the runner answers release requests with `queue_move` or `capacity_move` and takes nothing else of ADR-631 from `queue_move`;
    `sessions[].release:{reason:"device_short",within_s,cut,prompt_event_id?,requested_at}` – the hub asks the device to release this main session (`prompt_event_id` exactly with `cut: true`: the queue prompt of the turn to cut and repeat;
    `requested_at`: the hub's time and identity of the request, new for every new request after `busy`, after its timeout or after the session's next start), each `requested_at` answered once with `session_release` (05-runner.md §6.7);
    `sessions[].parent_elsewhere:true` with `child_prompts:[{operation_id,params_event_id,triggered_by}]` – a child the hub placed on this device for a parent on another device and its instructions the device has neither accepted nor refused yet, while their operation is `accepted` or `executing` (the `subagent.request` and the routed `subagent.instruct` operations;
    the device starts it although it did not ask for it), and with it `jobs:true` – the hub keeps a job of this child reported running (`jobs` of its `session_transition`; the device reports again while that differs from its own work VM jobs);
    `remote_children:[{session_id,parent_session_id,state?,accepted?,refused?,setting_failure?}]` – children of this device's sessions placed on another device (until an hour after their end) with their state at the hub, the `subagent.instruct` operations the child's device accepted and those it refused for good (`refused:[{operation_id,code}]`, the device fails the operation with `code`),
    each while the parent's device has not completed the operation, and for a child that failed at its start because no model access serves the model it took from its owner's setting for subagents `setting_failure:{model_id,reason}` (ADR-1032 §3: the device fails the `subagent.request` with the sentence that names the setting, §8.3);
    `failovers[].cut:true` – the session repeats a turn the device of `from_session` cut for a move: the accepted row of the cut prompt is reopened (also on the same device) and the restore waits for the final checkpoint of `from_session`.
    `review2_models:{<base>:<model>}` (ADR-1882) – the hub's decision of the Review 2 model of each base of the approval policy that names a preferred one; the device's gates take it, and without it for such a base they refuse with `decision_missing review2_models`.
    `review2_fallbacks:{<task_id>:{reason,model,preferred,at}}` (ADR-1882 amendment of 2026-12-23) – per task of the device's sessions whose Review 2 fell back to the base's `review2_model`, the newest reason (`logs_read`, `credential`, `quota`, `start_failed`, `no_device`), the model the reviewer ran on, the preferred model and the time; visible only, no gate of the device reads it.
    `mac_bookings:[{booking_id,wg_id,minimum_hours,minimum_until,ends_at,holder_session_id,holder_seq}]` – only while the switch `mac_booking` is on (ADR-1106): the live bookings of a dedicated Mac whose box is in this device's stock.
    The runner books a box for a member's booking that has none, gives the Mac to the holder whose `holder_seq` is above the one it carried out, ends a booked Mac at `ends_at`, never before `minimum_until`, and one the list no longer names once its minimum period passed.
    `central:{api:3,functions,executor,certificates,operations,routed,renewals,platform_head?}` (rule E-62, ADR-538 steps P1, P2 and P4, §4.16a; `agent_hub.central.device_state`;
    `api` 2 since step P2: the function `measurement` and `renewals`), sent to every active device: `functions` the functions that run centrally now (empty for a device of an organization and while no valid central executor announced one), `executor` the device is named in a valid central certificate, `certificates` the valid central certificates (empty for a device of an organization),
    `operations` for a central executor the accepted operations routed to it, `routed` for the device of the sessions its operations routed to a central executor that are open or ended recently, `renewals` for a central executor the pending renewals runner devices handed to it that nobody confirmed (`[{handover_id,device_id,subscription_id,owner_id,base_version,sealed,sig}]`, oldest first,
    at most 8), `platform_head` for a central executor the `seq` of the hub's stored platform-log head (it refuses a hand-over whose sender its copy shows decertified or whose signature fails only once its verified copy reached it).
    Since step P4 also `minted` for a central executor: the hashes of minted GitHub tokens runner devices handed to it that it did not confirm (`[{handover_id,device_id,owner_id,ref,sealed,sig}]`, oldest first, at most 8; 04-crypto.md §4.15h), and the function `revocation`; an older runner ignores both.
    `relay?` for a central executor that announced `central.relay`: `{sessions}` (ADR-538 §3a, §4.16a).
    `builds?` for a central executor that announced `central.builds` (ADR-538 §4c point 2, `agent_hub.centralbuilds.store.executor_orders`): its running image builds `[{build_id,rule,head,state,step,attempt,device,placement,size,sha256}]`.
    In it `rule` is the rule's item of the build's version as the root signed it, `step` the step the build orders (`judge`, `fetch`, `publish`, null while the device builds) and `attempt` the retries so far.
    `build_rules?` next to `builds`: the newest signed item of every build rule, removed ones included (`executor_section`, at most 1000), which the executor verifies and judges a rule's conflict with the other rules against.
  - `ci_placements?` (ML-20, `agent_hub.ciplace.store.device_orders`, spec 16 §18.1a): for a device that announced `ci.placed_check`, while the feature `ci_check_anywhere` is on or, with it off, while checks placed on the device have not ended, the CI checks the hub placed on it from another device's controller that have not ended, `[{id,wg_id,epoch,ticket,cpus,state,cancel,order_sealed}]`.
    The order is sealed under the workgroup key (04-crypto.md section 4.11e) and opened by the device only; absent for every other device.
  - `ci_place?` (ML-20, with `ci_placements` and only with it): true only while the feature `ci_check_anywhere` is on; the controller's device asks `room` and hands a check to the hub only while it is true, never on the presence of `ci_placements` alone.
  - `guest_links?` (ML-06, `agent_hub.guestlink.device_state`): true to a platform device while the feature `guest_hub_link` is on, else absent (also from an older hub); the runner calls the guest link routes only while it is true, never by a rule of its own; the section runs no statement (the device's kind comes with its key).
  - `central_builds?` (ADR-538 §4c point 3, `agent_hub.centralbuilds.store.device_orders`): for a platform device that announced `ci.central_build`, the builds placed on it that it builds or uploads, `[{build_id,executor,channel,task_id,org_id,wg_id,session_id,kind,cpus,timeout_seconds,max_bytes,head,placement,state}]` - `kind` `branch` or `external` names the fixed command.
    No repository, branch, path, image or tag; absent for every other device.
    `org_id`, `wg_id` and `session_id` are the fixed task's organization, workgroup and newest main session (`store.with_owners`): the device checks and ends the build by that organization's credit and bills the CI VM to that session; a build whose task the hub no longer holds or that has no main session is not placed (a placed one stops) and ends `error` with `no_owner`.
    ADR-538 §4b (step P4, `agent_hub.central.device_state`): `api` 3, with `limits.api` 6, adds the fields below, each list at most `PAGE` (500) entries, oldest first, and a runner before it ignores them, so it keeps the behaviour of `api` 2.
    Every entry of `operations` names `handover` (the registration's mark), `boot_key` and `boot_sig` (null without `handover`; 04-crypto.md §4.15f);
    `checks` for a central executor the open pre-check requests the hub named it for (`[{operation_id,session_id,device_id,type,at}]`);
    open means the newest request of the operation, whose newest route still names this executor and the requesting device, that no answer followed, within the 30 minutes the transfer relay holds its items;
    `redeliveries` for a central executor the results the session's current device asked for again (`[{operation_id,session_id,device_id,boot_key,boot_sig,at}]`, `device_id` the device that asked, against whose key the executor verifies `boot_sig` and to which alone it gives the result's parts);
    only the newest request of an operation that neither a result nor `result_gone` answered, within the 30 minutes after which the hub answers the device `gone` itself;
    `transfers` for the device of a session the values that came for it - answered pre-checks, git metadata answers and posted results, also re-delivered ones and `result_gone` (`[{operation_id,kind,executor_id,channel,at}]`, `channel` the executor's archive channel as routing metadata, null while it reported none);
    only values the device has not taken, that no newer value of the kind, no newer pre-check request (for `check`) and no request for re-delivery (for the other kinds) replaced, within the 30 minutes the relay holds them, and a pre-check answer only while the session runs on the device.
    `checks` and `redeliveries` are sent only to a central executor, `transfers` only to a platform device that announced `central.handover`; the executor takes nothing of the branch keeper, which left the runner (ADR-538 §4b point 7, ADR-1316 P9a and D-4).
    The outcomes and obligations of merged pull requests and the conflicts of open ones are no fields of this section: they are the hub's own by rule E-88 ([ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) P8 and P9).
    Each absent: nothing of it
- Endpoint: `POST /v1/device/platform-join` **(ADR-471)**
  - Right: device
  - Request → Response: `{org_id,entry}` (the device's own `device_assign_org`: `by == device`, `platform_seq` of its valid certification, at the head `platform_join` of `GET /v1/device/state` named) → `{head:{seq,hash}}`; a certified platform device joins an organization with platform access by itself (04-crypto.md §4.7);
    `403 forbidden` for a device without a valid platform certification, `400 request_invalid` with the pointer for another entry, then the refusals of `POST /v1/orgs/{org}/log` (`platform_access_denied`, `seq_conflict`, `409 peer_outdated` while an active device of the organization has not announced `log.platform_join`, the log codes); a repeat of a stored entry answers the stored head.
    `GET /v1/device/state` carries `platform_join?:[{org_id,platform_seq,log_head}]` (up to 50 organizations with platform access in which the device was never a principal, or that it joined by itself and is no longer assigned to, and whose active devices announced `log.platform_join` and `log.org_assign`; only for a platform device that announced `log.platform_join`, left out while empty)
- Endpoint: `POST /v1/device/outbox`
  - Right: device (+ item rights)
  - Request → Response: `{items:[{origin_seq,item_kind,body}]}` (≤ 500 items, ≤ 4 MiB; pushes paced per device by a token bucket of one push per 100 ms with a reserve of 10 pushes, beyond it `429 rate_limited` with `Retry-After: 1`, ADR-048) → `{acked_through,results:[{origin_seq,status:"ok"|"replayed"|"rejected"|"reseal",error?,state?}]}` (`state`:
    the hub's session state of a refused `session_transition`, HOT-44)
- Endpoint: `GET /v1/device/pull`
  - Right: device:wg / org
  - Request → Response: `?cursor=<scope_id>:<seq>` (repeatable) `&kinds=` `&limit=` → every event kind except the watched kinds `session.terminal` and `browser.action` and the workgroup kinds no device reads (`support.info`, ADR-096; `ci.check`, ADR-691; `task.fields`, ADR-455 §2: sessions never need a task's custom values;
    `milestone.profile` and `milestone.item`, ADR-1049: the web and the hub read them;
    `agent_hub.device.pull.WG_KINDS`) in the wg scopes of assigned workgroups, plus `org.profile`, `wg.profile`, `member.profile`, `device.profile` and org-level `whiteboard.*` in the org scope (needed for `get_task_messages`, restarted sessions and duplicate results) and `settings.skills` (the skill sources of every session start, ADR-433 §1);
    at most `limit` events and at most 4 MiB of stored event bytes over all scopes (always at least one event; a scope that leaves events behind ends the page, `more` true; HOT-29);
    per scope only events sealed with an epoch at or above the first epoch the device held by the hub's verified log (the epochs whose holders include it, 05-runner.md §2.3), lowered to the epochs of the keys of an invitation package it accepted and to the oldest epoch of a wrap stored for it - the older ones are never returned, so the cursor moves past them with the first page,
    except `settings.skills` of the org scope, which comes of every epoch (ADR-433 §1); a pull with cursors and without `kinds` records the scopes it drained (`device_presence.inbox_drained`, `02-data-model.md` §2.1; kept, but the placement no longer reads it, ADR-819 §4).
    A kind of a feature that is off in the hub's environment is no kind here either: `kinds` that names it is `400 request_invalid` `/kinds`, exactly as for a name that is no kind (ADR-906 §11).
    `&task=` and `&ref=` (UUIDv7) narrow every scope to the events of one task or with one header `ref`, `&heads=true` adds `heads: {<scope_id>: <scope_seq>}`, the present position of every requested scope read in the same snapshot (ADR-538 §6a: a device begins a new workgroup scope at its present position and fetches older events only as named); a pull with either filter records no drained scopes
- Endpoint: `GET /v1/device/vnc/{request}` (WebSocket)
  - Right: device_addressed: the device of an active `vnc.open` root
  - Request → Response: the device's end of a VNC tunnel (ADR-106 §3, §4.10): `{"type":"paired"}` once the owner's client joined, then binary records relayed unchanged
- Endpoint: `GET /v1/device/terminal/{request}` (WebSocket)
  - Right: device_addressed: the device of an active `terminal.attach` root
  - Request → Response: the device's end of a terminal tunnel (ADR-544, §4.10): `{"type":"paired","session","access"}` once the person's client joined (the session the client named and the access the hub granted; the device refuses another session than its request's), then binary records relayed unchanged
- Endpoint: `GET /v1/device/workgroups/{wg}/tasks`
  - Right: device:wg
  - Request → Response: `?state=&before=&limit=` → task metadata as `GET /v1/workgroups/{wg}/tasks`
- Endpoint: `GET /v1/device/tasks/{task}`
  - Right: device:wg
  - Request → Response: → task, sessions (tree, states), operations (`id,type,state,error_code,result_event_id`) metadata; the runner also reads the state of each task it still holds rows of without a listed session (ADR-776: `closed`, or `404` for a task of a workgroup the device no longer serves, starts the task's wipe)
- Endpoint: `GET /v1/device/tasks/{task}/ci` **(CI-LOGS)**
  - Right: device:wg
  - Request → Response: `?before&limit` → `{events,more,next_before}`: the task's `ci.check` events of its workgroup scope newest first, in the form of the device pull, for the runner of a session that asks `get_task` with `ci` (ADR-080 clarification of 2026-12-16); the device pull never returns `ci.check`
- Endpoint: `GET /v1/device/workgroups/{wg}/usage` **(KOR-53)**
  - Right: device:wg
  - Request → Response: `?since&until&by=task|session&before&limit` → `{workgroup_id,since,until,by,total,rows,next_before}`: the sessions of the workgroup started in the period (or their tasks) with their whole usage counters, charged amount, runtime and operation counts; `total` on the first page only (ADR-097 §4)
- Endpoint: `GET /v1/device/workgroups/{wg}/audit` **(KOR-53)**
  - Right: device:wg
  - Request → Response: `?since&until&action&task&session&group_by=action&before&limit` → `{rows,next_before}` (the workgroup's audit rows newest first, as `GET /v1/orgs/{org}/audit` but with at most 16 `detail` entries the hub chooses, §8.1; without `since` the last 92 days, also for `operations`) or `{groups:[{action,result,count}],truncated}`
- Endpoint: `GET /v1/device/workgroups/{wg}/operations` **(KOR-53)**
  - Right: device:wg
  - Request → Response: `?since&until&type&state&group_by=type&before&limit` → `{operations:[{operation_id,task_id,session_id,type,state,error_code,created_at,finished_at}],next_before}` or `{groups:[{type,state,error_code,count}],truncated}`
- Endpoint: `GET /v1/device/workgroups/{wg}/metrics` **(KOR-53)**
  - Right: device:wg
  - Request → Response: `?entity_kind=session|vm|workvm&entity_id&metric&since&until&step` → `{entity_kind,entity_id,metric,points}`: the series of an entity of the workgroup (rules of `GET /v1/monitoring/series`, at most 1000 points; another workgroup's entity `404`)
- Endpoint: `GET /v1/device/logs`
  - Right: device
  - Request → Response: `?org=&after=` → membership-log entries; `GET /v1/device/platform-log?after=`
- Endpoint: `GET /v1/device/wraps` / `POST /v1/device/wraps`
  - Right: device
  - Request → Response: as §4.3 for the device as recipient / wrapper (W2)
- Endpoint: `POST /v1/device/operations`
  - Right: device:session
  - Request → Response: §8.3 → decision; while the feature `placed_test_runs` is on, the hub places a `test.run`'s VM by itself (ADR-1776, WORK-START with the kind `run`; for the test run this ends the deviation of E-78 that ML-19 names), a registration with `workspace_copy` is refused `400 request_invalid` and no decision names `handed_to` (ADR-631 addendum of 2026-12-12).
    The switch ships off in `dev`, `stg` and `prd`; while it is off the runner runs a `test.run` on the session's device as before and the deviation of E-78 stays open.
- Endpoint: `POST /v1/device/orchestrator-pairings`, `GET /v1/device/sessions/{session}/orchestrator`
  - Right: device:session
  - Request → Response: the keys an orchestrator session drew, with the device's signature `device_sig`, and the session's orchestrator work with the task owner's signed handover (KOR-57, ADR-082 §6; `11-agent-access.md` §4 and §11); `GET /v1/device/state` adds `orchestrators:[{session_id,step:"keys"|"handover",pairing_id}]`
- Endpoint: `GET /v1/device/credentials/{owner}/{kind}`
  - Right: device eligible for owner's CK
  - Request → Response: → record
- Endpoint: `PUT /v1/device/credentials/{owner}/{kind}`
  - Right: same, only while answering a device request of `owner` (`request_id`), or for the renewal of the second agent program's subscription login (`renewal: true`) only the device the hub elects to measure the owner (`quota_poll_owners`, with the central executors that take the measurement; `agent_hub.credentials.renewal.measures_owner`)
  - Request → Response: `{record,expected_version,request_id,bot_id?}` or `{record,expected_version,renewal:true}` → `{version}`; `bot_id` (ADR-706) required for `telegram_bot` (a `telegram.link`: the stored `bot_id` of `hub.telegram_bot_use`, unchanged), refused for every other kind (`400 request_invalid`, `/bot_id`)
  - Renewal (the owner decision of 2026-12-14, `subscriptions.api` 7): exactly one of `request_id` and `renewal`, else `400 request_invalid` with the pointer `/renewal`;
    `renewal: true` only for `openai_subscription` and only from the elected measuring device, any other kind or device `403 forbidden`; the measuring device without a stored record `404 not_found` (a new login comes with its request `program.login`).
    The rules 1 and 4 of the first program's further subscriptions (`PUT /v1/device/subscriptions/{id}` below: a re-seal under an older epoch, the author of the stored version) do not hold here: the owner's rotation of `CK` re-seals a user's record,
    and an admin's rotation of the organization's credential key re-seals the organization's record (`orgowned.rotate_org` with the record of `program_records` of `GET /v1/orgs/{org}/subscriptions`, all or nothing).
    The record is checked as every device write (form, author = the device, header owner and kind, the current epoch, `409 version_conflict` against `expected_version`).
    The second program's kinds and their renewal belong to the feature `multi_agent`: while it is off the hub answers every device write of them `403 forbidden` and announces `subscriptions.api` 6.
    The device side of the renewal (the second program's subscription login renewed by the one renewing device) is `05-runner.md` §10.2b.
  - An organization as `owner` (ADR-1882 as amended on 2026-12-21 and 2026-12-23): only the kind `openai_subscription`, the organization's one primary record of it (`records.ORG_PRIMARY_KINDS`), for every device that holds the organization's credential key, as its first-program subscriptions (`holds` for the read, `writes_for` for the write);
    any other kind of an organization, and any other device, is `404 not_found` for the read and `403 forbidden` for the write.
    An active admin's `program.login` naming the organization authorizes the write while it is answered; the renewal without a request applies to the organization's record as to an owner's, from the key holder the hub elects to measure the organization (`renewal.measures_owner`); only the reading of its quota stays with a central executor (the decision of 2026-12-22).
- Endpoint: `PUT /v1/device/telegram/{owner}` **(ADR-706)**
  - Right: device: only the device of the newest main session of the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`, also when closed), for that session (`403 device_not_assigned` for any other device or session, and for every device while the user has no such session on a device, also for an unknown or malformed owner:
    the route tells no device whether a user has a hosted orchestrator; the code `telegram.link` gives a device that does not serve)
  - Request → Response: `{session_id, state, refused, blocked, record_id, record_version, bot_id?}` → `{forwarded_group: {gap_s, wait_s}}` (ADR-911: how the device groups the user's text with the messages forwarded with it - the most seconds between the Telegram dates of two messages of one group, and the wait after the newest one before the hand-over;
    the hub's `FORWARDED_GROUP`, 2 and 3, on every taken status, also an unchanged one): the status of the owner's Telegram bot as metadata (`state` `ok`, `token_revoked`, `conflict`, `unreachable`, `mismatch` – never `unchecked`, the hub's own state until a device reports and again after a new record version of the same bot written by the owner or a link (not after a `CK` rotation),
    which `GET /v1/me/telegram` shows; `refused` and `blocked` counters) into `hub.telegram_bot_use` with `state_at` and the device; `404 not_found` for the serving device without a `telegram_bot` record;
    every report names the record (`record_id`, `record_version`) its state belongs to (`400 request_invalid` with the pointer of a missing one), and a report of any state of another record or of another version than the stored one (a new token, a link,
    a `CK` rotation or a record connected again came after it) is `409 version_conflict` with `detail.reason` `record_outdated` and `detail.expected` the stored version, and nothing is written - so a stale `token_revoked` never overwrites the `unchecked` of a new token;
    with `ok` the device also names the `bot_id` its `getMe` confirmed (required with `ok`, refused with every other state: `400 request_invalid` `/bot_id`); a `bot_id` that is not the stored one is stored as the state `mismatch`, releases the claim and is `400 request_invalid` `/bot_id`;
    every change of the stored state, claim, device or counters is audited (`telegram.status`, with `previous_*` when it replaces the counters or the device, and with `reported_*`, the counters it sent, for a stored mismatch, which keeps the row's counters and the device that counted them),
    and the device sends higher counters alone at most once per 300 s (`agent_runner.telegram.forms.COUNTER_WINDOW_S`); an unchanged report - also the same mismatch again - writes nothing and gets no `telegram.status` row, only the request pipeline's windowed `request.write` of an unchanged repeat (ADR-063 §1;
    the route is no generic write), so the bridge sends one before every poll and polls only after a `200` (05-runner.md §17.8); `ok` claims the bot for the owner (`claimed`) - only while that newest main session has not ended (`stopped`, `failed`):
    the device of an ended one still reports and takes no new claim, a held claim stays -, `token_revoked` and `mismatch` release the claim, and `ok` while another user's claim holds the bot is `409 id_conflict` with `detail.reason` `bot_in_use` (nothing written)
- Endpoint: `GET /v1/device/github-identities`
  - Right: as below
  - Request → Response: `?owner_id=` → `{identities:[{id,owner_id,owner_kind,primary,version,epoch,created_at,updated_at,app}]}` (`app` as in `GET /v1/me/github-identities`, ADR-681): every `github` record of the owner for an eligible device (so a device learns the records of an organization, e.g. the operator's account); `404` otherwise (KOR-47)
- Endpoint: `GET /v1/device/github-identities/{id}`
  - Right: device eligible for the record's owner: the user's `CK` (as above) or, for a company record, an active member device assigned to a workgroup of the organization
  - Request → Response: → `{owner_id,owner_kind,primary,record}` (KOR-47, ADR-078); clears the device's notice of the owner
- Endpoint: `PUT /v1/device/github-identities/{id}`
  - Right: eligible for the user's `CK`, only while answering a `github.connect` of that user
  - Request → Response: `{owner_id,record,expected_version,request_id}` → `{version}`; user records only (a company record is written by an admin, `403 forbidden`)
- Endpoint: `GET /v1/device/subscriptions`
  - Right: eligible for the user's `CK`
  - Request → Response: `?owner_id=` → `{subscriptions:[{id,owner_id,primary,version,epoch,created_at,updated_at}]}`: every `claude_subscription` record of the owner; clears the device's notice of `(owner, claude_subscription)`; `404` otherwise (KOR-69)
- Endpoint: `GET /v1/device/subscriptions/{id}`
  - Right: as above
  - Request → Response: → `{owner_id,primary,record}` (ADR-090)
- Endpoint: `GET /v1/device/mailboxes`
  - Right: eligible for the owners' `CK`
  - Request → Response: `?wg_id=` → `{mailboxes:[{id,owner_id,primary,record}]}`: the `mailbox` records whose release mirror names the workgroup and whose owner the device is eligible for, newest change first, at most 200 (KOR-74, ADR-099 §2); the runner uses a record only when its sealed release names the workgroup and its owner has explicit access there
- Endpoint: `POST /v1/device/mailboxes/{id}/use` **(ADR-904 S2c)**
  - Right: eligible for the owner's `CK`
  - Request → Response: `{owner_id,operation_id}` → `{}`: asked before a device uses the provider sign-in of a mailbox for a `mail.find`.
    The hub decides (rules E-76 and E-62, `mailboxes.store.device_use_allowed`): `operation_id` is an open `mail.find` (`accepted` or `executing`) this device executes by rule E-62 - for a session on a platform device only the valid central executor the hub routed it to (`central.is_executor`), never the runner device the session runs on,
    also when nothing was routed (the rule of `vault.store.session`); for a session on a device of an organization that device itself when nothing was routed -, the record is a `mailbox` of `owner_id` whose release mirror names the operation's workgroup, and the device is eligible for the owner's `CK`; anything else is `403 forbidden` (also a malformed ID).
    Every answer is audited as `mailbox.use` (`{operation_id}`, result `ok` or `denied`, the mailbox as target, the device).
    The hub cannot see which mailbox the operation names (its parameters are sealed): any mailbox released to the operation's workgroup passes - exactly the records `GET /v1/device/mailboxes` answers that device for it (ADR-904 §6, S2c note).
- Endpoint: `PUT /v1/device/mailboxes/{id}` **(ADR-904 S2c)**
  - Right: eligible for the owner's `CK`
  - Request → Response: `{owner_id,record,expected_version,operation_id}` → `{version}`: the next version of a mailbox record whose provider sign-in the device used and whose refresh token the provider rotated (author the device, sealed under the owner's current `CK` epoch; `expected_version` at least 1), decided by the same rule as the use above (`403 forbidden` otherwise, also a malformed ID);
    a stale version is `409 version_conflict` (the device does not write again).
    The mirror stays; the write is audited as `credential.put` like every credential write, with no account notification.
- Endpoint: `POST /v1/device/vault/items/{id}/use` **(ADR-904 S1a)**
  - Right: device:session
  - Request → Response: `{session_id,tool}` → `{id,scope,scope_id,kind,version,record}`: the sealed item for one use by the task of the session with one tool (ADR-101 decisions 2 and 4);
    which device may ask follows rule E-62 (ADR-538 §4, ADR-904 section 3): for a session on a platform device only a valid central executor (named in a valid central certificate, §4.16a) assigned to the session's workgroup, never the runner device the session runs on (`403`);
    for a session on a device of an organization (ADR-538 §6, D-538-1) only that device, checked like every `device:session` route (`contexts.store.own_session`, any depth: another device's or one in a workgroup the device is not assigned to `403`); an unknown session `404`, and it must not have ended (`404`);
    the item only for a device that holds the collection's key (personal: the owner's `CK` like the device credential reads, `credentials.eligibility.holds`; workgroup: assigned to it; organization: a device of it) - otherwise, like an unknown item, `404`;
    the hub refuses with `403 forbidden` and `detail.reason` `revoked`, `expired`, `workgroup` (the policy does not name the task's workgroup), `task`, `tool` or `owner` (a personal item for a task of another owner, or in a workgroup that is no longer one of the owner's private organization where the owner is the only writer - ADR-904 decision 13, checked again at each use:
    any other member of the organization added after the release, a further writer of the workgroup, or an active write release of the workgroup to support (ADR-096), ends the use there) or `vm` (a tool of a work or test VM - `work_env`, `test_env`, `vm_file` - without the owner's release of the item for the session's task that has not ended, set by the task's owner,
    while the task's workgroup has no other writer; ADR-904 decision 3, `PUT /v1/vault/items/{id}/vm`) or `kind` (a VM tool for a kind other than `api_key`, `login`, `secure_note`; ADR-904 S1c; the tool `ssh` for a kind other than `ssh_key`, S1d) or `confirm` (the tool `ssh` for a session the owner has not confirmed while the release asks for it; ADR-904 decision 9, S1d), in this order;
    every answer is audited as `vault.use` `{tool,reason?}` (result `ok` or `denied`, with the task, session, workgroup and device), never content.
    Used by the operation `web.request` (ADR-904 S1b, tool `web_request`) and by the `vault` items of `workvm_exec` and `test.run` (ADR-904 S1c, 13-work-vm.md §3), and by the `ssh_keys` of `workvm_exec` at the job's start and again before a message of a new or open agent connection once the hub's last decision ran out (ADR-904 S1d, tool `ssh`);
    for the tool `ssh` the answer also carries `session_vm_only` (true while the release asks for a confirmation per session: the device forwards the key only into a work VM of scope `session` of the asking session, ADR-904 decision 9) and `valid_seconds` (how long the decision holds, `store.SSH_VALID_SECONDS` = 5; the device refuses the key without it, `decision_missing`).
- Endpoint: `POST /v1/device/mailboxes/{id}/write-use` **(ADR-904 S2a)**
  - Right: device:session
  - Request → Response: `{session_id, operation_id}` → `{held_until, retry_after_seconds}`: the hub's decision on one use of a mailbox by a `mail.draft`, `mail.send` or `mail.label` (rule E-76): only the device the session may use credentials on (for a session on a platform device the valid central executor serving its workgroup, E-62;
    else `403`), only for such an operation of that session, `accepted` or `executing`, executed by the asking device (else `404`, also for an unknown mailbox);
    `403 forbidden` with `detail.reason` `workgroup` (the mirror does not name the task's workgroup or its owner has no access there), `owner` (a personal mailbox for another person's task or outside a workgroup of the owner's private organization where the owner alone writes, decision 13), `declined` or `unconfirmed` (a held send the owner declined or did not confirm within 15 minutes;
    held in the one hold of both stages, `agent_hub.vault.hold`, and decided through `PUT /v1/vault/items/{id}/confirmations/{operation}`); `held_until` null (and `retry_after_seconds` null): act now, a time: the hub holds this send for the owner's confirmation until then and the device asks again after `retry_after_seconds` (1-60, the hub's schedule, rule E-76;
    a hold without it is `decision_missing` on the device) (decision 8); audit `mail.use` (a held send once), never content
- Endpoint: `POST /v1/device/vault/items/{id}/use` with the tool `telegram` **(ADR-904 S2b)**
  - Right: device:session
  - Request → Response: `{session_id, tool:"telegram", operation_id}` → `{id,scope,scope_id,kind,version,record,held_until,retry_after_seconds}`: as above, and `operation_id` is required (`400 request_invalid` without it) - a `telegram.find` or `telegram.send` of that session, `accepted` or `executing`, executed by the asking device (else `404`);
    only a `telegram_account` item (`403`, reason `kind`); for a `telegram.send` the hub refuses a new send when ten sends with the item started in the minute before (`rate`) and, while the owner's confirmation per message is on (`PUT /v1/vault/items/{id}/send`), holds it:
    `held_until` the time it waits until (15 minutes after it was first asked) and `retry_after_seconds` (5, the hub's schedule, rule E-76) - the device sends nothing and asks again; declined `403` `declined`, not decided in time `403` `unconfirmed`; both null: act now (decision 8).
    Audit `vault.use` `{tool, operation_id, held?, reason?}`, a held send once
- Endpoint: `GET /v1/device/personal-rules/{owner}`
  - Right: eligible for the owner's `CK`
  - Request → Response: `?wg_id=` → `{id,owner_id,wg,record}`: the owner's `personal_rules` record of that workgroup by its mirror; `404` when there is none (the runner then uses the general record) or the device is not eligible (ADR-478 §3); the runner uses a record only when its sealed `wg` is the session's workgroup.
    Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §2 (rule [E-62](../KONZEPT.md#e-62), P4): the central executor reads the record and hands the rules to the guest sealed; a runner device of the platform is no longer eligible
- Endpoint: `PUT /v1/device/subscriptions/{id}`
  - Right: as above, while answering a `claude.login` of that user (`request_id`), or without `request_id` to re-seal a further subscription whose stored epoch is older than the owner's current one, or to renew one (ADR-092 §2: the device measures the owner now – `quota_poll_owners` – or wrote the stored version itself;
    the latter no longer for a platform device once a central executor that takes the measurement is eligible for the owner, §4.16a, ADR-538 step P2: it hands its renewal over instead; a central executor that takes the measurement writes such a renewal also when another executor measures - one handed to it, or its own after the duty moved, `expected_version` keeping a stale write out)
  - Request → Response: `{owner_id,record,expected_version,request_id?}` → `{version}`; never the primary record (`403 forbidden`)
- Endpoint: `GET /v1/device/requests/{id}` / `POST /v1/device/requests/{id}/responses`
  - Right: device addressed
  - Request → Response: → envelope / `{envelope}` → `{}`
- Endpoint: `POST /v1/device/requests/{id}/picture` **(ADR-100 amendment of 2026-12-12)**
  - Right: device addressed
  - Request → Response: `{envelope}` → `{}`: the picture of a check for humans of a `claude.login` root (another kind or a follow-up `403 forbidden`, an ended request `403`), a response envelope sealed to the requester with `seq` = its frame (1-100) and `final` false (`400 header_invalid` otherwise);
    the hub never stores it: it relays the newest one per request in the unlogged `hub.request_picture` (an older or equal frame is answered and dropped) until the next response after that frame's `verify`, the request's end or, at the latest, the next `requests.expire` pass after its expiry; no audit row, no stream frame (the `verify` response that follows tells the browsers)
- Endpoint: `PUT /v1/device/contexts/{object}/chunks/{index}`
  - Right: device:session
  - Request → Response: `{session_id,ct,kind?,size?}` (`size`: the sealed bytes of the whole object, its manifest's `size`; an object declared above its limit is refused at the first chunk sent, before anything of it is stored - ADR-111, addendum "a refused checkpoint stores nothing";
    a runner sends it only to a hub whose device state carries `contexts?:{api,max_object_bytes,log_max_object_bytes}`, the hub's limit of one checkpoint (`log_max_object_bytes` is still sent for older runners and bounds nothing since 2026-12-12, ADR-080 addendum of 2026-12-12); `ct` = one sealed chunk, 29 B – 2 MiB + 28 B, `04-crypto.md` §4.11;
    `kind` `context` (the default and the only kind: the hub stores no copy of code, also not encrypted - `log` and `workspace` are refused `400 request_invalid` at `/kind`, a chunk of such an upload begun before is `409 id_conflict` and its commit `400 request_invalid` at `/kind`; ADR-080 and ADR-631, addenda of 2026-12-12;
    a log stored before is read with `GET /v1/tasks/{task}/logs/{object}`); the body may use the 4 MiB batch limit) → `{replayed}`.
    A context's session must be a main session (`400 request_invalid` at `/session_id`) that runs or ran on the calling device in a workgroup it is assigned to (`403 forbidden`); the first chunk creates the object (`uploading`) for that session and device, another session or device under the same ID is `409 id_conflict`;
    identical bytes again `replayed: true`, other bytes at a stored index or a new chunk after the commit `409 id_conflict`.
    Quotas (`413 quota_exceeded`, `detail.quota {scope:"object"|"org",limit,used}`): `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES` per checkpoint, `AGENT_HUB_CONTEXT_ORG_BYTES` for every object of the organisation (serialised per organisation); each refusal is audited as `session.context_refused`
- Endpoint: `POST /v1/device/contexts/{object}/commit`
  - Right: device:session
  - Request → Response: `{manifest,sig}` → `{completed_at,replayed}`: only the author device of an assigned workgroup (`403`); the manifest (`04-crypto.md` §4.11) names exactly the object's IDs and an epoch of the workgroup (`400 request_invalid` at the field), its signature verifies with the device key (`401 signature_invalid`),
    `chunks`/`size`/`digest` equal the stored chunks `0..chunks-1` (`400` at the field).
    Atomically `complete`; the same manifest and signature again `replayed`, anything else afterwards `409 id_conflict`.
    In the same transaction (one commit per task at a time) the task's complete checkpoints beyond the newest `AGENT_HUB_CONTEXT_KEEP` (order §4.6.3; never the one just committed) are deleted; audit `session.context_saved {chunks,size,pruned}`
- Endpoint: `PUT /v1/device/contexts/{object}/chunks/{index}`
  - Right: device:session
  - Request → Response: `{session_id,ct,kind?}` (`ct` = one sealed chunk, 29 B – 2 MiB + 28 B, `04-crypto.md` §4.11; `kind` `context` (the default and the only kind: the hub stores no copy of code, also not encrypted - `log` and `workspace` are refused `400 request_invalid` at `/kind`,
    a chunk of such an upload begun before is `409 id_conflict` and its commit `400 request_invalid` at `/kind`; ADR-080 and ADR-631, addenda of 2026-12-12; a log stored before is read with `GET /v1/tasks/{task}/logs/{object}`); the body may use the 4 MiB batch limit) → `{replayed}`.
    A context's session must be a main session (`400 request_invalid` at `/session_id`) that runs or ran on the calling device in a workgroup it is assigned to (`403 forbidden`); the first chunk creates the object (`uploading`) for that session and device, another session or device under the same ID is `409 id_conflict`;
    identical bytes again `replayed: true`, other bytes at a stored index or a new chunk after the commit `409 id_conflict`.
    Quotas (`413 quota_exceeded`, `detail.quota {scope:"object"|"org",limit,used}`): `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES` per checkpoint, `AGENT_HUB_CONTEXT_ORG_BYTES` for every object of the organisation (serialised per organisation); each refusal is audited as `session.context_refused`
- Endpoint: `POST /v1/device/contexts/{object}/commit`
  - Right: device:session
  - Request → Response: `{manifest,sig}` → `{completed_at,replayed}`: only the author device of an assigned workgroup (`403`); the manifest (`04-crypto.md` §4.11) names exactly the object's IDs and an epoch of the workgroup (`400 request_invalid` at the field), its signature verifies with the device key (`401 signature_invalid`),
    `chunks`/`size`/`digest` equal the stored chunks `0..chunks-1` (`400` at the field).
    Atomically `complete`; the same manifest and signature again `replayed`, anything else afterwards `409 id_conflict`.
    In the same transaction (one commit per task at a time) the task's complete checkpoints beyond the newest `AGENT_HUB_CONTEXT_KEEP` (order §4.6.3; never the one just committed) leave the live tables and move to `context_object_removed` / `context_chunk_removed` (E-66); audit `session.context_saved {chunks,size,pruned}`.
    Amended 2026-12-14 (the owner's decision B, migration `20261214164822_narrow_archives`, ADR-111 addendum B): the chunks of a pruned checkpoint that a newer complete checkpoint of its session supersedes are deleted without a copy; its object still moves to `context_object_removed`
- Endpoint: `GET /v1/device/contexts/{object}` / `GET /v1/device/contexts/{object}/chunks/{index}`
  - Right: device:wg
  - Request → Response: → `{manifest,sig,created_at,completed_at}` / `{ct}` of a **complete** object of a workgroup the device is assigned to (a restore may run on any device of the workgroup); an upload in progress, an object of another workgroup or a missing chunk is `404 not_found`
- Endpoint: `GET /v1/device/attachments/{object}/chunks/{index}` **(new, ATT-01)**
  - Right: device:wg
  - Request → Response: → `{ct}` of a chunk of a **complete** attachment of a workgroup the device is assigned to (ADR-109 §5: the runner fetches the files a prompt names before it types the prompt (target of ADR-538 §4a, rule E-62, step P7: the party that seals the prompt to the session key fetches and opens them, and the runner carries ciphertext)); read log `read.device.attachment.chunk`;
    an upload in progress, an object of another workgroup or a missing chunk is `404 not_found`
- Endpoint: `POST /v1/device/sessions/{session}/browser/live`
  - Right: device:session
  - Request → Response: `{frame?}` → `{until,kbps}`: the live frame of the session's platform browser (`04-crypto.md` §4.13, ≤ 512 KiB ciphertext; KOR-44, `13-work-vm.md` §13.6); the session must run on the calling device in a workgroup it is assigned to (`403 forbidden`); `frame.session` must be the path's session and `frame.wg` its workgroup (`400 request_invalid`);
    without a valid watch lease `409 not_watched`.
    The frame replaces the session's latest frame and is sent to the watching streams; an empty body only answers the lease
- Endpoint: `PUT /v1/device/tasks/{task}/modes/{mode}` **(KOR-75)**
  - Right: device:wg
  - Request → Response: `{on, operation_id}` → `{mode: task_mode | null}`: the outcome of an `accepted`/`executing` `task.mode` of this task that the calling device registered (else `404`); on needs the operation's `triggered_by` with `wg:write` (`403`), who becomes `chosen_by` (way `sentence`); `409 mode_needs`;
    audit `task.mode_on`/`task.mode_off` with the device as actor (18-working-modes.md §3)
- Endpoint: `PUT /v1/device/tasks/{task}/monitor/runs/{run}` **(ADR-940)**
  - Right: device:wg
  - Request → Response: `{outcome, error_code?, started_at, ended_at, hits: [{digest, fingerprint, severity}], operations, result_sealed?, state_sealed?}` → `{wake_id}`: the report of a run the hub ordered for the calling device (the section `monitor` of the device state lists them);
    the hub classifies the hits by digest (new, changed, cleared), orders at most one wake per run (or pauses the monitor at its wake cap) and degrades the monitor on a failed run; a repeat changes nothing and answers the stored wake; audit `monitor.run`
- Endpoint: `PUT /v1/device/tasks/{task}/monitor/wakes/{wake}` **(ADR-940)**
  - Right: device:wg
  - Request → Response: `{}` → `{}`: the device that serves the task's main session delivered the wake (listed in the section `monitor` until then); a repeat changes nothing; audit `monitor.delivered`
- Endpoint: `PUT /v1/device/tasks/{task}/monitor/turns/{ref}` **(ADR-940 P3)**
  - Right: device:wg
  - Request → Response: `{}` → `{}`: the device that serves the task's main session reports that the turn a delivered wake's prompt (`ref` the wake) or the newest prompt of the owner's hosted orchestrator (`ref` that prompt's event) started ended - the end of exactly that turn, as the device saw it (ADR-940 §7).
    The section `monitor` of the device state lists these watched turns until then (`turns: [{task_id, kind wake|asked, ref}]`).
    A watch belongs to the main session its prompt went to (`turn_session`, `asked_session`) and is listed only to that session's device while it is live;
    when that session has ended (`stopped` or `failed`) without the report, the monitor's sweep moves the watch of the orchestrator's prompt to the session that took the task over (`moved_from`, `failover_of`) or else closes the watch (reason `session_ended`) and still orders the notice.
    The first report sets `monitor_wake.turn_ended_at` or `monitor.asked_ended_at` (reason `reported`) and orders the notice `turn_end` while the owner has a hosted orchestrator (its device is told); a repeat changes nothing; a device other than the one of the watch's session, a `ref` that is neither a delivered wake of the task nor its newest asked prompt, or a task whose mode is off `404`;
    audit `monitor.turn {kind, ref, reason, notice_id}`
- Endpoint: `PUT /v1/device/tasks/{task}/monitor/check` **(ADR-940 P2)**
  - Right: device:wg
  - Request → Response: `{operation_id, sealed, sha256, size, first}` → `{version}`: the outcome of an open `monitor.set_check` of this task that the calling device registered (else `404`): the check sealed under the workgroup key (04-crypto.md §4.11d) stored as the next version (`sha256` of the sealed bytes checked, `size` of the script);
    `first` (a newly drawn key salt) while a version exists `409 conflict` reason `check_exists`, a version without `first` while none exists `400`; the mode off or the task closed `409 conflict` reason `monitor_off`; audit `monitor.check_set {version, size, sha256}`
- Endpoint: `GET /v1/device/tasks/{task}/monitor/check/{version}` **(ADR-940 P2)**
  - Right: device:wg
  - Request → Response: → `{version, sealed, sha256, size}`: a stored check version (`404` for none); read resource `device.monitor.check`
- Endpoint: `GET /v1/device/tasks/{task}/monitor/runs/{run}/sealed` **(ADR-940 P2)**
  - Right: device:wg
  - Request → Response: → `{run_id, state, error_code, check_version, result_sealed, state_sealed}`: a run of the task with its sealed parts as reported (`404` for a run of another task); read resource `device.monitor.run`
- Endpoint: `PUT /v1/device/tasks/{task}/monitor/mutes/{digest}` **(ADR-940 P2)**
  - Right: device:wg
  - Request → Response: `{operation_id, hours?, ack}` → `{acked, muted_until}`: the outcome of an open `monitor.mute`: the open hit of the digest, else its newest row, acknowledged and/or muted for `hours` or until it clears (`muted_until` 9999-12-31, which the clear sets back to null); `ack` without `hours` only acknowledges; a digest never reported `404`; `409 monitor_off`;
    audit `monitor.mute {digest, hours, ack}`
- Endpoint: `PUT /v1/device/tasks/{task}/monitor/interval` **(ADR-940 P2)**
  - Right: device:wg
  - Request → Response: `{operation_id, interval_s}` → `{interval_s}`: the outcome of an open `monitor.configure`; `409 monitor_off`; audit `monitor.update {interval_s}` by the device when it changed
- Endpoint: `PUT /v1/device/tasks/{task}/modes/{mode}/driver` **(KOR-75)**
  - Right: device:wg
  - Request → Response: `{driver: {step, counters, next_at, at}}` → `{on}`: the driver state as metadata while the mode is on (an older report changes nothing; a new step name is audited `task.mode_driver`); the device state section `task_modes {api, tasks}` carries the modes and the last reported state of the tasks of the device's live sessions
    A mode without a device driver (`drivers: []` in the catalogue, such as `auto_merge`, `monitor` and `coordinator`; ADR-1417) takes no report: `404 not_found`, nothing changes; its `driver` in `task_modes` is always null, since the hub keeps such a state for itself.
- Endpoint: `POST /v1/device/pr-links`
  - Right: device:session
  - Request → Response: `{session_id,epoch,tag,sealed?}` → `{replayed}`: the opaque tag of a pull request a session of the task created - the main session or a subagent (a subagent's link was refused with `400` at `/session_id` before DRAFT-PR) - (ADR-072 §8) and its sealed body (`04-crypto.md` §4.11a, KOR-48;
    absent or null from an older runner), rights as for a chunk but without the main-session condition; the epoch must be one of the workgroup (`400` at `/epoch`); the same tag for the same task again `replayed` (from the session that registered it with another `sealed`, the body is replaced: CI-02), for another task `409 id_conflict` (the first task keeps it);
    a tag a person linked is replaced by the device's link (audit `pr.linked {epoch, replaced:true}`, ADR-084 §1).
    An older hub refuses `sealed` (`request_invalid` at `/sealed`); the runner then registers once more without it
    **PR-LINK-SAME:** the optional `aliases` `[{epoch,tag}]` (at most 64) are the tags of the same pull request under the workgroup's other epochs the device holds, at most one per epoch and none under the epoch of `tag` (`400 request_invalid` at `/aliases` otherwise).
    The hub marks the links of the workgroup among them with the oldest one (`agent_hub.contexts.same`, audit `pr.same {epoch, same_epoch, same_tag}` per link), for a new link and a replay alike, so the workgroup's open list counts the pull request once; an older hub refuses the field, and the runner registers once more without it
- Endpoint: `GET /v1/device/pr-links/{wg}/{epoch}/{tag}` **(CI-02)**
  - Right: device:wg
  - Request → Response: → `{task_id,session_id,linked_by,sealed,created_at,outcome,outcome_at}` as `GET /v1/workgroups/{wg}/pr-links/{epoch}/{tag}`, for a workgroup the device is assigned to; any other workgroup, and an unknown or malformed epoch or tag, `404 not_found`.
    The CI area of a runner opens `sealed` with the workgroup key and takes only a link a session registered: the attribution of a pull request another device's session created (16-ci-runners.md §18.6); read audit `read.device.pr_link`
- Endpoint: `GET /v1/device/github-events?after=` **(ADR-798 addendum 1)**
  - Right: device, `device` (platform devices only, else `403 forbidden`)
  - Request → Response: `{events:[{seq, event, action?, epoch?, sealed?, received_at}], next, more, epoch?, hooks:[{owner, delivered_at?}]}`: GitHub's webhook deliveries after `after`, their routed fields `{head_sha, number, repo, state}` only sealed for the platform key of `epoch` (`04-crypto.md` §4.15;
    the device opens them, the hub keeps none in the clear) (absent: none, `next` the current end), oldest first, at most 500 (`more`: ask again after `next`), the epoch new deliveries are sealed for (top-level `epoch`, absent while none is certified: a device counts the hooks live only while it holds its key), and the owners of the active hooks with their last delivery (`delivered_at`;
    a runner of before the sealing reads `last_delivery_at` and so is never live against this hub, which is updated first) (§4.17); a malformed `after` `400 request_invalid` (read resource `device.github_events`).
    The hint `github_events` (§6.2) says that there is more
- Endpoint: `POST /v1/device/work-start` **(WORK-START)**
  - Right: device, `device` (a session of the device; for `ci` also a session of a workgroup the device is assigned to with a pull-request link, else `403 forbidden`)
  - Request → Response: body `{session_id, ticket, cpus, kind, action}` (`ticket` 16 hex digits chosen by the runner, `cpus` an offered size of the device's class else `400 request_invalid`, `kind` `work` or `ci`, `action` `poll`, `refuse` or `close`) → `{state}` (`waiting`, `moving`, `grant`, `grant_yield` or `closed`) or the final `impossible` (**WORK-DISK**).
    The kind `run` (a `test.run`, ADR-1776) adds `operation_id` and `declared` (the command's resource declaration `{cpus, memory_mib, disk_gib}` or null): `cpus` is a size some class offers, and the hub places the run by itself on the least loaded eligible device whose class's table holds the declaration, the session's own device judged like every other.
    Only while the feature `placed_test_runs` is on; off, a ticket of the kind `run` is `400 request_invalid` but its `close`, and no device state names `run_placements`, so runners run their test runs as before.
    Its answer is `{state: placed, placement_id, device_id, placement_state, duplicate, reason, outcome}` or `{state: unplaced, reason}` (`pending`, `turn`, `busy`, `disk`, `refused`, `ineligible`); it is never granted on its caller, and the run's order, workspace and result pass between the devices on their sockets (§6.2).
    `grant_yield` is a grant whose disk fits only with the device's ready agent pool VMs, which the runner then gives back.
    A signed device polls a session-owned ticket, refuses its grant or closes it.
    The hub weighs the disk of the size with the device's disk figures (contracts/changes/WORK-DISK.md): no grant while it does not fit the caller's device now, no move to a target where it does not fit now.
    The answer `impossible` of WORK-DISK is `{state, reason, need_mib, max_mib, message}`.
    `impossible` with `reason` `disk`: no device the session may use can ever hold the disk; with `wait`: the ticket waited for the disk or the move of its task longer than 300 s; the ticket is closed with it.
    A run ticket ends `impossible` with `wait` also when it waited `ineligible` longer than 300 s from the end of its last attempt, or when five of its attempts ended before their start (`starts.attempts`, ADR-1776 section 6).
    The third answer `impossible` is `{state, reason, cpus, max_cpus, message}` with `reason` `cap` (**ADR-2054**): while the switch `work_vm_one_core_all` is on, a ticket of the kind `work`, or of the kind `run` of a placed test run (ADR-1776), above 1 core (`cpus` 2 to 64, `max_cpus` 1, `message` the rule and what to do) gets it on `poll` and on `refuse`.
    It is answered after the session check and before the size check, the poll without the placement lock and every lock (`starts.dispatch`, `work_cap.start_refused`); the caller's ticket is closed with it (a run's live attempt with it), and the kind `ci` never gets it.
    A run whose attempt already started never gets it: it runs on, and an ended one answers its outcome (`starts._run_started`).
    A work grant belongs to the session's device; a run's grant names the device its attempt is placed on until that device accepts it and holds its VM.
    A CI caller on another device needs a workgroup assignment and a pull-request link of the session.
    Each device can collect and close only its own tickets.
    The hub derives the RAM from the device class and the requested cores.
    Only a judgement, which may grant, takes the placement lock (the global audit lock), before the task and session rows, and takes those rows `SKIP LOCKED` (`agent_hub.capacity.starts`, "Lock order"); a new ticket, a due `poll` and every `refuse` are judged.
    A `close` answers without that lock and without either row; the `poll` of a live grant, of a ticket before its retry time and of a ticket whose task's release was asked answers without that lock and takes the same rows `SKIP LOCKED` and the ticket (`starts._unjudged`, ADR-1191).
    The `poll` of a run ticket that places nothing - a closed ticket, one with a live attempt, one before its retry time - answers without that lock the same way (`starts._unjudged_run`); a new run ticket and a due one without a live attempt are judged under it.
    While another writer holds either row, a `poll` or `refuse` answers `503 unavailable` with `Retry-After: 1` and changes nothing; the runner sends the same action again, and a `close` needs neither row.
    Stored in `hub.work_start` (no audit row of its own: the generic `request.write`), a run's attempts in `hub.run_placement`; see 13-work-vm.md §2, §7 and §12.2a.
    **ML-18**: while the switch `work_vm_anywhere` is on and the caller announced `work.placed`, a ticket of the kind `work` is placed on the first eligible device with room by the occupancy order, the caller's own device one candidate among the others, and no session or task moves for it (`agent_hub.workplace.store`).
    Its answer is `{state: placed, placement_id, device_id, placement_state, reason}` or `waiting` (a wait without any device names the reason `ineligible` in the ticket); a closed ticket whose VM booted answers its placement, and a `close` ends its placement that has not started.
    Every other caller, and every caller while the switch is off, keeps the answers above; while it is off the hub reads nothing more for it and places nothing new.
    The switch gates only new placements: a ticket placed while it was on that comes back on the path of these answers (the switch off, or its caller without `work.placed`) is never answered as the caller's own grant.
    A grant on another device, a live placement or a size of another class makes it judged anew in the caller's class, and its unstarted placement ends `cancelled` with the reason `withdrawn`.
    A `close` ends that placement too, and a closed ticket whose VM started on a placement answers that placement.
    The switch stays off until the session's calls reach a placed VM between two devices (the sealed records of `agent_runner.workvm.remote` over a stream between the devices, which is not part of this endpoint).
- Endpoint: `POST /v1/device/work-placements/report` **(ML-18)**
  - Right: device, `device` (the placement's target, else `404 not_found`); served whether the feature `work_vm_anywhere` is on or off, so a placement made while it was on is settled after it went off (the switch gates only new placements)
  - Request → Response: body `{placement_id, event, reason?}` (`event` `accepted`: it obtained the VM, `refused` with a reason, `alive`, `started`: the VM booted, `ended`: it deleted the VM) → `{state}`: the placement's state after the report.
    A live placement whose source no longer holds it (its session ends, its task closed, or before the start its ticket's time lapsed) ends `cancelled` on this report; a report of a placement that ended answers its state, and the target deletes the VM.
    Stored in `hub.work_placement` (no audit row of its own: the generic `request.write`; its history in `hub.row_history`).
- Endpoint: `POST /v1/device/work-placements/cancel` **(ML-18)**
  - Right: device, `device` (the placement's source, else `404 not_found`); served whether the feature `work_vm_anywhere` is on or off, like the report
  - Request → Response: body `{placement_id, reason}` (`released`, `stopped`, `session_ended`, `task_closed`, `restart`) → `{state}`: a live placement ends `cancelled` and its ticket closes; an ended one keeps its state.
- Endpoint: `POST /v1/device/run-placements/report` **(ADR-1776)**
  - Right: device, `device` (the attempt's target, else `404 not_found`); only while the feature `placed_test_runs` is on, else no route (`404`)
  - Request → Response: body `{placement_id, event, reason?, token?, outcome?}` (`event` `accepted`, `refused`, `alive`, `started` with a fresh 32-hex `token`, `ended` with the run's `outcome`) → `{state, go, keep_until?}`: the attempt's state after the report, `go: true` only to the one start of the operation (again to the same token).
    For an ended attempt the answer adds `keep_until`, until when the hub keeps its result open (`RESULT_KEEP` after the end); the target keeps its sealed copy that long.
    A live attempt whose source no longer holds it (its session ends, its task closed, its operation ended, or before the start its ticket's time, renewed for one attempt lease by every ask of the source also after the ticket gave its grant back at `accepted`, lapsed past the hub's grace) ends `cancelled` on this report and is answered so; the target stops.
    A report of an attempt that ended answers its state; an `accepted` of a running attempt renews nothing.
    Stored in `hub.run_placement` (no audit row of its own: the generic `request.write`; its history in `hub.row_history`).
- Endpoint: `POST /v1/device/run-placements/cancel` **(ADR-1776)**
  - Right: device, `device` (the attempt's source, else `404 not_found`); only while `placed_test_runs` is on
  - Request → Response: body `{placement_id, reason}` (`operation_ended`, `session_ended`, `task_closed`, `credit_exhausted`, `restart`) → `{state}`: a live attempt ends `cancelled` and its ticket closes; an ended one keeps its state.
- Endpoint: `GET /v1/device/launcher/orders` **(ML-03)**
  - Right: device, `device` (platform devices only, else `403 forbidden`); only while the feature `vm_launcher` is on, else no route (`404`)
  - Request → Response: no query → `{orders:[order], report_s}`: the minimal VM launcher of the calling runner device fetches the hub's queued orders whose `expires_at` has not passed, oldest first, at most 32 (`contracts/launcher/objects.json` `order`, [ADR-2020](../adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) section 4).
    An order is `{schema, id, device_id, kind, created_at, expires_at, params, key_id, sig}`: `kind` `start`, `stop` or `delete`, `params` of the kind, and the hub's Ed25519 signature over `agent-launcher-order/v1`, a line feed and the canonical JSON of the order without `key_id` and `sig`; `report_s` is 15 (E-71).
    A served order stays in the list until its result is posted; the launcher carries out an order once by its ID (read resource `device.launcher_orders`, `contracts/changes/ML-03.md`).
- Endpoint: `POST /v1/device/launcher/orders/{id}/result` **(ML-03)**
  - Right: device, `device` (platform devices only, else `403 forbidden`); only while `vm_launcher` is on
  - Request → Response: body `{schema, outcome, fault, tail}` (`launcher-result/v1`: `done`, or `failed` with one fault of the closed list and at most 2,048 characters of `limactl`'s error) → `{state}` (`done`, `failed` or `expired`).
    The first result of a queued order ends it and clears its boot data (audit `device.launcher_order`, actor the device); a result of an order that ended already changes nothing and answers the recorded state; another device's order or an unknown ID is `404 not_found`.
- Endpoint: `POST /v1/device/launcher/report` **(ML-03)**
  - Right: device, `device` (platform devices only, else `403 forbidden`); only while `vm_launcher` is on
  - Request → Response: body `launcher-report/v1` (version, uptime, the time of the measurement, the instances with the state Lima writes, the images, the capacity with the disk terms of D-2020-15, the launcher's health, the orders it carries out and the evidence snapshot of D-2020-17 or null) → `{open_orders}`.
    `open_orders` is the count of the device's queued orders, so the launcher fetches at once when there is work.
    Stored as the newest report of the device in `hub.launcher_report` (no audit row of its own: the generic `request.write`); an evidence snapshot stays until the next one.
- Endpoint: `POST /v1/device/guest-links` **(ML-06)**
  - Right: device, `device` (platform devices only, else `403 forbidden`); only while the feature `guest_hub_link` is on, else no route (`404`)
  - Request → Response: body `{vm_kind, vm_id}` (`vm_kind` `work`, the device's work VM `wvm-<8 hex>`) → `{link, code, expires_at, hub}`: a new link of the VM's guest with its single-use enrollment code (32 random bytes, b64u), the time the code ends (10 minutes after the link) and the hub's origin (ADR-2020 D-2020-9, `contracts/changes/ML-06.md`).
    The hub keeps only the code's SHA-256; the device hands the code to the VM once and keeps nothing of it; more than 128 links made by one device within 10 minutes is `429 rate_limited`, whether their guests report or not.
    Stored in `hub.guest_link` (no audit row of its own: the generic `request.write`).
    A runner calls this route and the next one only while its device state names `guest_links` (section `guest_links` of `GET /v1/device/state`: true to a platform device while `guest_hub_link` is on, else absent).
- Endpoint: `GET /v1/device/guest-links` **(ML-06)**
  - Right: device, `device` (platform devices only, else `403 forbidden`); only while `guest_hub_link` is on
  - Request → Response: no query → `{links:[{vm_id, link, state, enrolled}], report_s, own_ask_max_s}`: the device's links made or heard within 10 minutes, newest first, one per work VM - its newest enrolled link, else its newest link - at most 128 (read resource `device.guest_links`).
    `state` is the hub's: `live` (the guest reported within 75 s and its job helper answered), `pending` (no report yet, within 75 s of the link or its enrollment) or `silent`; the device takes `live` as the VM's answer only within `own_ask_max_s` after the VM last answered an ask of the device itself and asks every other VM itself (13-work-vm.md section 7, health and alarm).
    `report_s` is 30, how often a guest reports in seconds.
    `own_ask_max_s` is the hub's 600 (`store.OWN_ASK_MAX_S`, 1 to 3600 in the contract); a device that reads no such value, or one outside the contract, asks every VM itself.
    `enrolled` says that the VM's guest signed in with the link: the device then asks for no new link of the VM, also after a restart.
    Ended links are left out, and the one link per VM is chosen in the statement before the limit.
- Endpoint: `POST /v1/device/guest-links/end` **(ML-06)**
  - Right: device, `device` (platform devices only, else `403 forbidden`); only while `guest_hub_link` is on
  - Request → Response: body `{vm_id}` → `{ended}`: the device deleted the work VM, and every live link of it ends (`end_reason` `deleted`, the rows stay); `ended` is how many, 0 on a repeat.
    A runner calls it when it deletes a work VM, only while its device state names `guest_links`.
    While a sign-in of the VM holds the VM's link lock, the end is `429 rate_limited` with `Retry-After: 1`; the runner sends it again after the wait the hub names while its device state still names `guest_links`, and a refusal without one is logged, with the age bound of 7 days as the backstop.
- Endpoint: `POST /v1/guest/enroll` **(ML-06)**
  - Right: anon (rate class `guest`: 3 000 per minute and source), proven by the single-use code and a signature of the new key; only while `guest_hub_link` is on
  - Request → Response: body `{schema, code, public_key, proof}` (`guest-enroll/v1`; `proof` the guest's Ed25519 signature over `agent-guest-enroll/v1`, the code and the public key, each on a line of its own) → `{link, report_s}`.
    The code signs in once and only before it ends; a wrong, used or ended code is `404 not_found`, a wrong proof `401 signature_invalid`.
    Two sign-ins of one VM, and a sign-in and the VM's end, change the VM's rows one after the other under the VM's link lock, which is never waited for: the one that finds it held is `429 rate_limited` with `Retry-After: 1`, and the guest asks again after it within its sign-in's deadline.
- Endpoint: `POST /v1/guest/health` **(ML-06)**
  - Right: anon (rate class `guest`), proven by the guest's own signature; only while `guest_hub_link` is on
  - Request → Response: body `{schema, link, seq, sent_at, uptime_s, helper_ok, jobs_running, sig}` (`guest-health/v1`; `sig` over `agent-guest-health/v1` and the fields in that order, each on a line of its own) → `{report_s}`.
    An unknown or not enrolled link is `401 key_unknown`, a wrong signature `401 signature_invalid`, a `sent_at` more than 120 s from the hub's time `401 time_skew`, a `seq` not above the last one `401 nonce_replayed`.
    A link that ended - its VM deleted, superseded by a newer link of the VM that signed in, or older than 7 days (`store.LINK_AGE_MAX`) - is `401 key_revoked` and its report refreshes nothing; a `sent_at` of the contract's form that is no date (February 31) is `400 request_invalid`.
    The report replaces the one before in `hub.guest_link` (no audit row of its own: the generic `request.write`); no content of the VM is sent or stored.
- Endpoint: `POST /v1/device/github-budgets` **(ADR-1051)**
  - Right: device, `device` (platform devices only, else `403 forbidden`)
  - Request → Response: body `{budgets:[{identity, resource, limit, remaining, reset, seen, counted, held, longest, sessions}], apps?:[{slug, events}], owners?:[{owner, open}]}` (at most 64 budgets, 20 Apps, 100 owners;
    the CI controller's report comes through its runner) - the answer adds `apps:[{slug, missing}]` (the routed webhook events an App does not send) and `owners:[{owner, silent_s, silent}]` (owners with an active hook and open pull requests: seconds since their hooks' last delivery, `silent` above 30 minutes;
    owners without an active hook are not kept): a central executor's GitHub budgets - per identity (`account:<id>`, `installation:<id>`, `app:<id>`, else `key:` and a digest) and resource GitHub's last word to it (Unix seconds), what it counted, held and held longest per lane (`write`, `read`,
    `background`) since its last report and the window's sessions (at most 200) → `{budgets:[{identity, resource, limit, remaining, reset, sessions, floors:{read, background, fair?}, following:{read, background, fair?}, low}], valid_for, next}`:
    the merged view of each budget across the executors - the window of the newest word (ties: the earliest reset), the limit and remaining of its word with the most used (its lowest remaining while the limit stays), the sessions of all -
    with the floors of its lanes decided by the hub (a write never waits), the floors of the next window, the low alarm, how long the executor goes by it and when it reports next; a budget without a current window is left out.
    `fair` (ADR-1051 addendum of 2026-12-23) is the remaining below which the fair share holds a session over its even part: the read floor plus the reads' demand until the reset at their measured rate times 1.25; optional, an older executor ignores it and an executor without it holds as before.
    Stored in `hub.github_budget_word`, `_count` and `_window` (no audit row of its own: the generic `request.write`)
- Endpoint: `POST /v1/device/pr-outcomes` **(HOT-53)**
  - Right: device:session
  - Request → Response: `{items:[{session_id,epoch,tag,outcome,at}]}` (1–50; `outcome` `merged`, `closed` or `open` again, `at` GitHub's time) → `{items:[{epoch,tag,found,task?}]}` in the order asked: what became of pull requests the device's sessions opened, named by the tags of their links (repository and number stay on the device).
    Since ADR-1153 an item may also carry `reviews`, `instructed` and `pull`, and the answer `obligation` and `read_reviews` per item and `core_repos`.
    Repository and number stay on the device, except a merged pull request of a core repository the hub named in `core_repos`, which the device names in the clear (`pull {repo, number}`, ADR-1153 with ADR-1137 section 6).
    An item whose session is unknown, did not run on the device or lies outside its workgroups, or whose link is unknown, a person's or another session's, is `found:false` and changes nothing; a changed outcome is stored with the link and audited `pr.outcome {epoch, outcome}`.
    A merge never waives Review 2 or its fixes ([ADR-1153](../adr/1153-a-merge-never-waives-review-2-or-its-fixes.md), `agent_hub.tasks.obligations`): a runner of that change sends every merged item with `reviews {review1, review2}`, the A38 review facts at the merged head, two words, never a comment.
    They are `unread` until the device read them on the hub's order (`read_reviews`: while none were read for the link, and while its obligation waits for its reviews or its instruction, at most 10 links per answer), and both `none` for a base whose rule asks no A38 reviews.
    With `read_reviews`, an item whose task fell back to the base's Review 2 model also carries `review2_fallback` (ADR-1882 amendment of 2026-12-23): that model, which a Review 2 of the merged head may name beside the decided one; an older runner reads past it.
    Read facts that are not complete and clean open an obligation of the link (`hub.merge_obligation`); `unread`, `none` and an item without `reviews` (an older runner) open none.
    A run the hub carried over to the merged head of a named core pull request in the working mode `coordinator` ([ADR-1468](../adr/1468-carry-over-of-reviews-in-the-coordinator-mode.md)) counts first: its `missing` or `stale` is `ok` (Review 1) or `clean` (Review 2) before an obligation opens, and the words are kept as read.
    `obligation` = `{id, state, instruct, session_id?}` for a link that has one: `state` `review`, `fix` or `met`; `instruct` while no `instructed` was reported for it, with `session_id` the session the device hands the instruction to (the task's newest main session on the reporting device); the device then names it in `instructed`.
    By rule E-88 the outcomes and obligations of merged pull requests come from the hub's own state and the hub writes the instruction ([ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) P8 and P4); the central executor reports none of them (ADR-538 §4b point 6).
    Then, per task, the system's completion (`agent_hub.tasks.completion`, ADR-387): an open task whose pull requests all ended, on which no agent works and nobody is asked (attention `done` or `blocked`,
    no session running or starting) and which nobody reopened since its last outcome arrived is closed like `POST /v1/tasks/{task}/close` with `completed_by` `system` and audit `task.close {by:"system", reason:"pulls_done", pulls, epoch, tag, outcome, at}` (the number of its pull requests and the link of the last that ended).
    `task` = `{task_id, state}`: `completed` (booked by this request), `closed` (already closed) or `open` with `waiting` `pulls_open`, `agent` or `reopened`.
    Since ADR-1153 a task with an open obligation, or with a merged link whose facts were never read, is not closed this way either: it stays `open` with `waiting` `obligation` or `reviews`.
    One request closes at most 5 of the tasks the completion books (`agent_hub.tasks.completion.CLOSE_IN_REQUEST`, the first by task ID; ADR-1191 section 4, accept and return).
    Every other one is `open` with `waiting` `completing`, its outcomes stored with the request; the job `contexts.pulls_done` below closes it within its next pass with the same close and audit, and the device's next report of it answers `closed` (contracts/changes/ADR-1191-pr-outcomes-completing.md).
    A prompt afterwards reopens the task as before.
    Outcomes the watch settles (ADR-608, amendment of 2026-12-12, point 6): no device reports here the link a device made from its session's `github.merge_base` row (`POST /v1/device/pr-involvement`, role `resolved_conflicts`, while the session neither created nor adopted the pull request);
    the hub's job `contexts.pr_watch_outcomes` (every 60 s) books its outcome from the conflict watch's kept state instead - `merged` or `closed` at the hub's time of the read that saw it, `open` again for a later `clean` or `conflict` read of a link it booked `closed` - audited `pr.outcome {epoch, outcome}` with the hub as actor, followed by the same completion of the task;
    an outcome recorded at or after the watch's read wins over that read.
    The same job books the watch's `merged` (never its `closed`) of every other link of a session while its device has not reported it yet (HOT-53, 2026-12-16); a merged link of that kind keeps its task open with `waiting` `reviews` until its device reported the review facts at the merged head, and fixes no obligation before.
    Before it books, the same job writes the watch row of a closed task's link from the hub's reader (ADR-608 amendment of 2026-12-22, `watch.reader_ended`; `POST /v1/device/pr-watch` above): no outcome is booked, no task is completed and nothing is audited by it.
    Reconciliation: the hub's job `contexts.pulls_done` (every 60 s) applies the completion again to every open task whose pull requests all ended, on which no session runs or starts, whose attention record is `done` or `blocked`, which nobody reopened since its last outcome and that has no open obligation, so a task closes also when no report arrives after its agent went idle.
    [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4 (rule [E-62](../KONZEPT.md#e-62), step P1, built; §4.16a): a device named in a valid central certificate may also report for sessions that ran on a platform device - never on a device of an organization (D-538-1) - in a workgroup it serves (checked as for its own sessions), since the outcome reads move to the central executor with P4
- Endpoint: `POST /v1/device/relay-grants` **(ADR-538)**
  - Right: device:session
  - Request → Response: `{items:[{session_id,grant_id,boot_key,sealed}]}` (1-500) → `{stored:[grant_id], refused:[{grant_id,reason}]}`: the session grants a central executor issued for the central model relay, each sealed to the session's boot key (`04-crypto.md` §4.15d; the hub cannot open it).
    Stored (`hub.relay_grant`, appended) only from a valid central executor that announced `central.relay` (else `not_central`), for a session the hub lists to it in `central.relay` (else `not_listed`) and for the session's current boot key (else `stale_key`); the device of each session that got a grant receives the hint `reconcile {}` and finds it in `sessions[].relay` (`agent_hub.central.relay`)
- Endpoint: `POST /v1/device/central-builds/steps` **(ADR-538 §4c)**
  - Right: device:session
  - Request → Response: `{build_id,step,outcome,reason?,digest?,tag?}` → `{state}`: the central executor's report of a step of an image build it was ordered in `central.builds`.
    `published` of an external image rule names `digest` (`sha256:<64 hex>`, the signed manifest) and `tag` (its revision tag), both or neither; the hub keeps them on the row and in the audit row `central_build.state`.
    The hub takes `digest` and `tag` only with `published` of the step `publish` of an external rule's build in `upload` or `publish`, and `published` of an external rule only with them; any other report that names them, or lacks them there, changes nothing (`agent_hub.centralbuilds.loop.on_step`).
    `judge` ends `build`, `unchanged` or `retagged`, `fetch` ends `fetched`, `publish` reports `received` and ends `published` or `failed`; every step may end `head_moved`, `unreachable` (ordered again, at most five times per head) or `error` with its reason.
    Only from the build's executor (else `404 not_found`); a report that does not fit the build's state changes nothing and answers its state; the build's executor and device receive the hint `reconcile {}` (`agent_hub.centralbuilds.store.step_report`).
- Endpoint: `POST /v1/device/central-builds/reports` **(ADR-538 §4c)**
  - Right: device:session
  - Request → Response: `{build_id,outcome,reason?,size?,sha256?,placement?}` → `{state}`: the runner device's report of a build placed on it - `started`, `built` with the size and SHA-256 of the image archive, or `failed` with `exit`, `timeout`, `oversized` or `error` (the head's download or the VM failed) (`400 params_invalid` for another combination).
    `failed` with `refused` comes with the `placement` it was ordered, and a `placement` comes only with `refused` (ADR-1774 §1.4): the device refused the VM before it existed, nothing ran.
    The build goes back to `placing` with the reason `refused` and is placed on another eligible device; every device that refused the head stays out of its placements for the hub's refusal hold (`AGENT_HUB_REFUSAL_HOLD_SECONDS`, at least two intervals of the build loop), the fourth refusal included.
    While no eligible device can take it, it waits `placing`; the fourth refused placement ends it `error` with `refused`, and the next poll judges the same head again, since that last placement ran nothing.
    Only from the build's device (else `404 not_found`); a report that does not fit changes nothing (`agent_hub.centralbuilds.store.device_report`).
    A `refused` of another placement than the build's current one does not fit either.
    A device sends `refused` only for an order of `central_builds` that names `replace_refused: true`; for an older hub it reports `error` as before.
- Endpoint: `POST /v1/device/ci-placements/room` **(ML-20, ADR-2020)**
  - Right: device
  - Request → Response: `{session_id, cpus}` → `{room}`: whether an eligible device of the session's workgroup has room for a CI check of `cpus` cores now (spec 16 §18.1a, `agent_hub.ciplace.store.room`); decides and writes nothing.
    Only from a device assigned to the session's workgroup for a session whose pull-request link is registered (else `403 forbidden`), only while the feature `ci_check_anywhere` is on (else the route does not exist).
- Endpoint: `POST /v1/device/ci-placements` **(ML-20, ADR-2020)**
  - Right: device
  - Request → Response: `{session_id, cpus, ticket, epoch, order_sealed}` → `{id, state, reason, target_id, result_sealed}`: the controller's device hands a CI check to the hub, which stores the request (`requested`, `target_id` null) and answers it.
    The hub's job `ciplace.place` places it on the first eligible device with room (ADR-1452 order), outside the request, or ends it `gone` with `no_room` when none has room (spec 16 §18.1a, `agent_hub.ciplace.jobs`).
    `ticket` is the digest of the check's key and the run nonce of that run of the check, `order_sealed` the order under the workgroup key of `epoch` (04-crypto.md section 4.11e, at most 16 KiB).
    A repeated ticket answers its row as it stands, so a device whose answer was lost asks again with the same ticket; a re-run gets a new nonce, so it never adopts an earlier run's placement.
    The job tells the target `reconcile {}` once it placed the check.
    No route of a placed check takes or waits for the global audit lock (ADR-1191); their write log rows wait for their place in the audit chain while another transaction holds it (`agent_hub.audit.readwait`).
- Endpoint: `POST /v1/device/ci-placements/poll` **(ML-20, ADR-2020)**
  - Right: device
  - Request → Response: `{ids}` (1 to 50) → `{placements}`: the states of the caller's placements (`requested` until the job placed it), `result_sealed` only with `ended`; another device's ID is left out; reads only.
    The job places a `placed` check whose target has been offline for 120 s anew (or ends it `gone` with `lost`) and ends a `running` (claimed) one whose target has been offline for 900 s `gone` with `vm_lost`, never placing it anew.
    Both bounds count from the time the target went offline (its `disconnected_at`, or its last heartbeat when that is stale), never from the placement's age or before the claim.
    Each round selects only the rows whose bound has passed; the job decides each row under its row lock and checks it again there, so a report that came in between is never overwritten.
    A request the job could not place within 30 s (`UNPLACED_AFTER`, while another transaction held the placement lock for every try) ends `gone` with `unplaced`, and so does every `requested` one at once while the feature `ci_check_anywhere` is off.
    Its source runs the check itself only on such an answer of the hub (`no_room`, `refused`, `lost`, `unplaced`) and keeps no deadline of its own (E-76).
    Served whatever the feature, like `cancel` and `report`: a placement made while it was on finishes and is reported after it was switched off.
- Endpoint: `POST /v1/device/ci-placements/cancel` **(ML-20, ADR-2020)**
  - Right: device
  - Request → Response: `{id, reason}` (`superseded`, `closed`, `stopped`) → the placement: a `requested` or `placed` check ends at once (`ended`, reason `cancelled`), a `running` one is cancelled by its target, which reads the cancel in its order.
    `404 not_found` for a placement that is not the caller's; served whatever the feature `ci_check_anywhere`.
- Endpoint: `POST /v1/device/ci-placements/report` **(ML-20, ADR-2020)**
  - Right: device
  - Request → Response: `{id, state, result_sealed?}` → `{state, cancel, claimed}`: the target's report - `running` (the claim, sent before the target obtains the VM), `ended` with the sealed result (at most 32 KiB, only with `ended`; the target bounds it), `refused`, or `gone`.
    `refused`: its VM was refused before it existed, also after the claim (ADR-1774 §1.4), or the target holds no workgroup key of the order's epoch (before its claim); the check is `requested` again and the job places it on the next eligible device, else it is `gone` with `refused` and runs on its controller's device.
    `gone` (no `result_sealed`): the target cannot seal the result of the check (it holds the key of the order's epoch no longer); the check ends `gone` with `unsealed`, is never placed anew, and its controller ends it `error` with that reason.
    `claimed` is true while the check is `running` on the caller: the acknowledgement of the claim, without which the target obtains no VM and starts nothing (spec 16 §18.1a, D-14); a repeated claim of its own row is acknowledged again, a claim of a row no longer placed on the caller is not.
    A report that does not fit the placement's state changes nothing; `404 not_found` for a check never placed on the caller (`agent_hub.ciplace.store.report`).
- Endpoint: `GET /v1/device/pr-watch` **(ADR-608)**
  - Right: device:wg
  - Request → Response: → `{items:[{wg_id,epoch,tag,sealed,task_id,origin,session_id,session_state,state,told_key,checked_at}], notices:[{wg_id,epoch,tag,task_id,conflict_key,sealed,session_id}]}`: the central conflict watch (`agent_hub.contexts.watch`).
    `items` (at most 500, the least recently reported first (`polled_at`), never reported before all, so a device with more reads the rest in its next reads):
    every link of an open task - whatever made it (`origin` `device:<session>` or `user:<person>`) - with a sealed body and no final outcome (or the outcome `closed` the hub booked from the watch for a link made from a `github.merge_base` row, which may be reopened) and not reported `merged`, and every link with a sealed body whose auto-merge outcome is pending (state `merging`:
    the hub ordered a merge and has not taken its outcome; also with an outcome, reported `merged`, of a closed task, wanted by nothing any more, with the workgroup switch off or without a valid merge account, until the device's report of that attempt is taken), in a workgroup the device serves, whose task's newest main session is on the device, in any state (`session_id`, `session_state`);
    `state` and `told_key` are the stored state and the conflict a session was told of, `checked_at` the hub's time of the report that read that state or of the hub's own write of the link while its task was closed (ADR-608 amendment of 2026-12-22), whichever came last.
    Each is null before the first report; a device that no longer knows when it read the pull request `clean` takes `checked_at` for that read.
    `notices` (at most 50, those of links read with their last report first, then oldest first): the conflict notices that wait for an open task whose newest main session is on the device and live (not `failed`, `stopped`, `stopping`), while the link has no final outcome and its stored state is a conflict (also a newer one than the notice names:
    the device then takes only the person sealed into it); `sealed` is the notice of `04-crypto.md` §4.11b.
    An item of a link that is a candidate for auto-merge (ADR-695 §10 point 2; `auto_merge.effective` of the link routes) or has such a pending outcome carries `auto_merge` `{identity_id, protected_paths, release_bases, checks, attempt, pending_attempt?}`: the merge account (the only identity of the device's `ready`, `dispatch` and the settling of a stored attempt; it merges nothing since WP-29a;
    null for a link whose outcome is pending while the workgroup switch is off or names no merge account that is still a company record of the organization enabled for the workgroup), the built-in protected paths of ADR-695 §4 as globs (`**` and `*` as in `.gitignore`), the branches that are never an auto-merge base (`staging`, `main`), the extra named checks of the link,
    and `attempt`, which a hub since WP-29a (RG-04, ADR-1932) always sends null: it orders no device to merge (a hub before it sent `{id, head_key, facts_key, merge_method, head_sha}` here, which a runner of WP-29a records `outdated` with no GitHub write);
    for a link whose outcome is pending on the device - an attempt a hub before WP-29a ordered - `pending_attempt` `{id}` - the attempt to report, never an order:
    the device reports the outcome it stored for it, or records an attempt it has no row for as `outdated` (it never began it, and never will) and reports that, which ends the pending state (a later candidate gets a new attempt; after a person's setting `merged` is taken and a refusal or `outdated` starts the link afresh as the setting asks, §4.6).
    A link whose attempt the hub's merge executor carries out ([ADR-1660](../adr/1660-merge-requests-merge-grants-and-one-merge-executor.md) section 3) is `merging` with `attempt` null and no `pending_attempt`: the device carries nothing out and reports nothing for it, and the hub takes the executor's outcome at the link's next report.
    A link the device cannot open (no record of its session, no key of its epoch) is reported `checking` and carries nothing out: the attempt its item names (`attempt` or `pending_attempt`) is reported like a pending one, so it leaves `merging` too.
    A row the device holds without an outcome (its daemon stopped during the merge call) is settled from the pull request with the merge account, so while `identity_id` is null, or while the device cannot open the link, it is not reported - the link stays `merging` and assigned until the account is valid again and the link opens, and nothing merges meanwhile;
    the device keeps a task's attempt rows until each is reported - by the answer that took its outcome, or by `POST /v1/device/auto-merge-attempts` (below) - (`05-runner.md` §6.8).
    A closed task's report of such a link renews only its place in this order.
    Any other item has no such field.
    **ADR-608 amendment of 2026-12-12:** the links also include every link with a sealed body and no outcome of a closed task (no pending auto-merge outcome) that an open task works on - the task with the newest `pr_involvement` row of the link's epoch and tag in a working role (`created`, `adopted`, `pushed`, `rebased`, `resolved_conflicts`, `asked`);
    such an item names that task, its newest main session, its row's `sealed` body and `origin` (which the device opens like a link's), and `told_key` counts only a conflict a session of the watching task was told of.
    Every item carries `tell` (boolean): the stored state is a conflict of an open task whose current key no session of the watching task was told of, for which a notice waits or that is untold for `watch.TELL_AFTER_S` (300 s since the time the conflict became untold - its first report,
    or the first key after one a session of the task was told of) - an older device then tells the session itself in every live state, also an idle or suspended one the branch keeper's round would tell (`05-runner.md` §11.5).
    **ADR-1316 P9a (pull request #1965, contracts/changes/ADR-1316-P9a.md):** a runner without the branch keeper tells every live session itself and ignores `tell`; it no longer sends the reason `keeper`, which the hub still takes from an older runner.
    **ADR-1316 P3 (2026-12-21, contracts/changes/ADR-608.md):** every item carries `core` (boolean: the link's workgroup belongs to the core organization of `AGENT_HUB_CORE_REPOS_ORG`), and the answer `core_repos` (the coordinated core repositories, `owner/name` in lower case, as `GET /v1/device/core-repos` lists them; empty for a device outside the core organization).
    An item whose link a report named in the clear (`POST`, below) carries `pull` `{repo, number, state, head, head_sha, base, base_sha, text_due, text_mark}`, the hub's state of the link derived from its reader's row of ADR-1137
    (`hub.core_pull`: `merged`, `closed`, `checking` while GitHub's merge state is not computed for the current head and base, else `conflict` or `clean`; `base_sha` the tip of a conflict, else null),
    with `text_due` true while the reader's head, base, base tip or GitHub's `updated_at` moved since the mark of the last judgement of the title and text (`pr_link_watch.text_mark`; false for an ended pull request) -
    only while `hub.core_pull_task` ties that pull request to the link's watching task and the reader keeps its repository current (`reader` `ok`, no `read_error`, no `read_failure`); an item whose kept pull request it does not tie carries no `pull`, the device reads it nowhere, and past the bound its `untold` names the hub's reason `untied` (no item carries `unbound` any more).
    The device reports that state as it is and reads GitHub only where the hub asks (`05-runner.md` §11.5).
    **ADR-2032 (contracts/changes/ADR-2032-rounds.md):** while the switch `rounds_from_hub` is on, the assignment reads two more columns of the rows it joins, and while the reader's row is at most `FRESH_S` (120 s, `pulls.device_pull`) old (`GREATEST(read_at, reconciled_at)`, ADR-1490) `pull` also names `ended_at`
    (GitHub's `merged_at` of a merge, else null) and `served_until` (that time plus `FRESH_S`), which the device's outcome round takes instead of its own read for a merge and the open state until then; a close it reads at GitHub.
    With the switch off the statement and the item are those of before.
    The join and the tie are part of the assignment's one statement and the list one statement per read for a device of the core organization, none per link.
    Read audit `read.device.pr_watch`
- Endpoint: `POST /v1/device/pr-watch` **(ADR-608)**
  - Right: device:wg
  - Request → Response: `{items:[{wg_id,epoch,tag,state,conflict_key?,told_session_id?,notice?}]}` (1–100; body up to the event batch limit of 4 MiB, as 100 sealed notices are about 2.2 MB; `state` `clean`, `conflict`, `checking`, `merged` or `closed`;
    `conflict_key` exactly with `conflict`, `told_session_id` and `notice` only with it, `400` at the item's pointer otherwise) → `{items:[{wg_id,epoch,tag,found,wake?}]}` in the order asked.
    An item of a link the device does not watch (outside its workgroups, unknown, of a closed task or of a task whose newest main session is on another device; a `told_session_id` that is not that session) is `found:false` and changes nothing.
    Otherwise the state is stored (`pr_link_watch`: `checked_at` and `polled_at`, `conflict_since` from the first `conflict` report after a state that was not one - it stays across newer conflict keys); `checking` (pending data, or a link the device could not read) only renews `polled_at` of a stored state, which orders the assignment (`checked_at` stays the time the stored state was read;
    a link's first report creates its row, a first `checking` with both times of that report); `clean`, `merged` and `closed` drop the waiting notice.
    With `told_session_id` the conflict counts as told (`told_key`, `told_at`; `wake` `told`) and the link's waiting notice goes.
    With `notice` (a conflict no live session of the device could take): `wake` `told` when that key was told already (nothing kept); `wake` `waits` with nothing kept when another writer holds the task row (the report never waits for a task row; the device reports the conflict again with its next tick);
    else the notice is kept for the task (`pr_link_notice`, one per link, a new key replaces it) and `wake` is `live` (the newest main session lives:
    it gets the notice through `notices`), `started` (the newest main session ended `failed` or `stopped`, no person stopped it, for a failure HOT-51 would start an attempt itself and has not given up on the task, the closing of the task did not end it (ADR-608 §3), that session was not itself started for a notice, and the task is open:
    a new main session is created like a follow-up, its first transition `requested` with the reason `platform_branch`, no `triggered_by`; like HOT-51's attempt it takes over the prompts its predecessor did not deliver, §4.6.3, and HOT-51's count of attempts goes on across it) or `waits` (it waits for the next main session of the task).
    A closed task answers `found:false` (its conflict stays visible from the last report; it is never reopened) - except a link whose auto-merge outcome is pending (assigned above):
    only its `auto_merge` is decided and its place in the assignment order is renewed (`polled_at`) - no other merge state is stored, no notice kept, no session started and no `pr.conflict` audited, so a conflict it reported counts as new (`detected`) once the task is reopened.
    A closed task's conflict stays visible only until the hub stores its reader's state of the pull request over it, which clears the conflict (job `contexts.pr_watch_outcomes`, ADR-608 amendment of 2026-12-22).
    Audited on the task `pr.conflict {epoch, event}` (actor the device, target the link): `detected` for a new conflict key, `told` when a session was told of the current one, `started` when a session was started for its notice; a report that only confirms a known state audits nothing.
    **Auto-merge (ADR-695 §10 points 3-6, ADR-1316 P5):** an item whose assignment carried `auto_merge` may carry `auto_merge` `{attempt}` - `attempt` the outcome of an ordered merge `{id, outcome (merged, refused, outdated), code}` or null.
    The hub builds the facts of the head itself (`agent_hub.automerge.hubfacts`, kept in `hub.core_pull_facts`) and decides on them only while they are fresh (`hubfacts.fresh`: built for the pull request's current head without a failure since, at most 10 minutes ago, after the reader's newest change of the pull request, its checks and its review comments, while the reader reads the repository).
    `facts` (`api/objects.json#/$defs/auto_merge_facts`) and `read_error` an older runner still sends are taken in their form and ignored (contracts/changes/ADR-695.md, removed once every runner is past it).
    The hub's head key is its own (the repository, the number and the head SHA hashed) and its facts key the hash of the facts it decided on; orders, notices and tells carry `head_sha`, the head in the clear, beside the head key.
    For a found item the hub decides in the same transaction (`agent_hub.automerge.store.decide`, after the merge state was kept; the report takes the audit lock before any row of such an item) and answers `auto_merge` `{state, reason, attempt}`:
    first the outcome of the open attempt (another attempt's outcome changes nothing) - `merged` ends auto-merge of the link (`merged`), `refused` counts against the head (after three refusals of one head `stopped`, else `waiting`/`refused`, and only new facts are ordered again), `outdated` drops the attempt and the same report's facts are decided again;
    after a person's setting restarted the link while the attempt was open (`restarted`, §4.6), a `refused` or `outdated` of that attempt does not count against the head: it is audited and the link starts afresh as the setting asks (`waiting`, refusals 0, no stored facts), and the same report's facts are decided with a new attempt ID;
    then, for a candidate without an open attempt, no fresh facts `waiting` with the reason `agent_hub.automerge.reads` names (`read_throttled`, `read_failed`, `not_tied`, `not_core`, `not_read_yet`, with `detail`),
    the first missing condition of `enums/auto-merge-reasons.json` (`agent_hub.automerge.conditions`, fail closed) `waiting` with it
    (`not_eligible` right after the reasons without facts for a head in no class, ADR-1276, decided on the class of the hub's facts for every link, also one set `on` or of a task with the mode, with its `class_reason` kept on the state),
    or - none missing and facts other than those of the last ordered attempt - a new attempt (`merging`), which goes only to the hub's merge executor (ADR-1660 section 3, a request of origin `auto_merge` or `merge_order` keyed by the attempt); the answer's `attempt` is always null (WP-29a, RG-04: no device merges).
    An attempt the hub cannot hand over is taken back and the link waits with the reason why, decided again at its next report, audited as `waiting` when the head or the reason is new and never told to the task:
    `executor_unavailable` (the hub hands nothing over - executor, `merge_criteria_hub` or the shared provider not ready - or its merge writer cannot write for the link's organization), `out_of_scope` (the repository is outside the organization's authorized scope) or `constraints_unjudged` (the executor cannot pass the workgroup's own constraints, ADR-1316 D-7).
    The outcome of an attempt a device still holds from a hub before WP-29a is taken from the report as above.
    While an attempt is open, a report without its outcome changes nothing.
    A link that is no candidate any more takes the pending outcome of its attempt as above (`merged` audited and counted also when the outcome route or the task's completion came first) but gets no new order;
    it answers its shown reason, with `state` `waiting` where the shown state is null because that field of the answer is never null (`reason` `workgroup_off` or `no_merge_account` when the switch holds it, null when nothing wants it or its pull request ended without the hub's merge) and orders nothing.
    Audited `pr.auto_merge {epoch, event (ordered, merged, refused, outdated, stopped, waiting), attempt, reason, code, …facts}` (actor the device, or `hub` for the hub's own decision below; target the link; the facts as flat flags and states, never a key or a time).
    Counted after the commit as `agent_auto_merge_total{result}` (the log line `metric agent_auto_merge_total result=<event>`).
    The event `waiting` is audited when a candidate's head or first missing condition is new, the `class_reason` of a head waiting `not_eligible` changed, or its facts became unread; its `attempt` is null, and a row with `not_eligible` carries `class_reason` in place of `change_class`.
    **ADR-695 section 10 point 9 (2026-12-22, #2083):** the hub also takes this decision itself, without a report, for a link of a pull request its own records show finished, under the same locks and conditions.
    It does so right after a facts build and in its job `automerge.hub_decide` (`agent_hub.automerge.hubdecide`), keeps only a decision that handed an attempt to its merge executor and carries no `ready`, `dispatch` or `tell`, and the next report answers such a link `merging`.
    **ADR-608 amendment of 2026-12-12:** an item with `checking` or `conflict` may carry `reason` - why the device did not read the link (`pending`, `unopened`, `owner_gone`, `no_owner`, `identity`, `not_connected`, `repo_not_allowed`, `quota`, `github`, `failed`) or did not tell its conflict (`handed`, `waiting`, `in_turn`, `keeper`);
    with another state it is `400 request_invalid` at `/items/<i>/reason`.
    **ADR-1316 P3 (2026-12-21):** an item may carry `pull` `{repo, number, text_mark?}`, the link's pull request in the clear, which the device sends only for an item with `core` true of a repository `core_repos` lists (a malformed one is `400` at its pointer), with the `text_mark` of the `GET`'s `pull` when it judged the title and text this round because the hub asked;
    the hub keeps it with the link's watch (`pr_link_watch.repo_id`, `number`, written by the report's writes of the watch - set-based, and item by item with the same statements -, no statement of its own)
    only for a listed coordinated core repository of the core organization, ignores any other name, and a later item without it keeps what is kept;
    the name is never the binding by itself (the `GET` serves the state only while `hub.core_pull_task` ties it to the watching task);
    the mark is kept with the judgement (`pr_link_watch.text_mark`, in the statement that keeps `text`, also without `text` for a repository that states no rule), and a judgement without one clears it.
    The hub keeps it with the state (`pr_link_watch.reason`; `checking` renews it with `polled_at`, a settled state clears it) and keeps `conflict_at`, the time the conflict became untold - its first report, or the first key after one a session of the task was told of; a newer key of a conflict nobody was told of (the base moved) keeps it.
    A link of a closed task that an open task works on (the `GET` above) is found for that task: its notice is kept for it, a session of it is started for it and its sessions' reports count.
    **ADR-1088 (feature `auto_fix_conflicts`; contracts/changes/PR-AUTO-FIX.md):** while the switch is on, an item of the `GET` carries `auto_fix {open, fixing}`: `open` true while `fixing` is not empty, `fixing` the pull requests (`<owner>/<name>#<number>`, lower case, possibly none) of the watching task's orders that are open, or taken while their turn runs.
    The hub cannot read which pull request a link names: the device hands no conflict notice of its own only for a link whose opened pull request an open order's `chat {repo, number}` names (the same as in `fixing`), and reports that link `told_session_id` with the session that took the order; the hub marks and deletes no link notice for it.
    The `POST` carries nothing new of auto-fix: the hub decides on its central pull request state, not on a device's report (`GET /v1/device/fix-orders` below).
    While the switch is off, none of this exists and the watch works as above.
    The job `contexts.pr_watch_untold` (every 60 s) audits on the watching task `pr.conflict {epoch, event: untold, reason}` (actor the hub) for every link past the bound (`untold` of the link list), once per reason since the time it counts from
- Endpoint: `GET /v1/device/fix-orders` **(ADR-1088 §6; feature `auto_fix_conflicts`)**
  - Right: device:wg
  - Request → Response: → `{orders:[{id,task_id,session_id,priority,prompt_id,text,chat,rehand_after_s,hold_s}]}`: the open orders (`ordered`, `handed`) of the hub's decision to fix a merge conflict, of the open tasks whose newest main session runs on the calling device, in the workgroups it serves (at most 100, oldest first).
    `priority` is 1; `prompt_id` is a UUIDv7 derived from the order and the session (the order's time, bits of SHA-256 over both IDs), so a repeated hand-over to that session is the same prompt and a woken session gets its own;
    `text` is the instruction v2 the hub built (ADR-1088 §9); `chat` `{repo,number,head_sha,base_ref,base_sha}` the facts of the sealed chat event `pr.fix_instruction` the device writes with the hand-over.
    `rehand_after_s` (300) is the time after which the device hands a handed order again whose prompt was not taken, and `hold_s` (900) the longest it holds a person's prompt back behind a handed priority-1 prompt that was not taken.
    The hub sends the hint `fix_order_now` when it makes or re-opens an order; read-logged `read.device.fix_orders`; while the switch is off the route does not exist (`404`).
- Endpoint: `POST /v1/device/fix-orders/{id}` **(ADR-1088 §6; feature `auto_fix_conflicts`)**
  - Right: device:wg
  - Request → Response: `{outcome,session_id,code}` (the order's session every time; `code` only and always with `refused`, else null; another body `400`) → `{state}`:
    `handed`, `taken` (the device reports the order's link told for ADR-608 itself, above), `lost` (ordered again for the next session; a task whose newest main session ended is woken, ADR-1088 §6a) or `refused` (with the guest's `code`: the order ends `lost` with reason `undelivered`, told once as `pr.conflict_unfixable`).
    An order of another device's session, or one that is unknown, is `404 not_found`; an outcome of an order that is not open, or a repeated `handed`, changes nothing and answers its state.
    While another request holds the order's pull request longer than 50 ms (ADR-1088 §14) it answers `503 unavailable` with `Retry-After: 1` and takes nothing; the device reports the outcome again with its next fetch.
    Audited `pr.auto_fix {pull_id, event, order_id, reason, code}` (actor the device); counted as `agent_auto_fix_total{event}`; while the switch is off the route does not exist (`404`).
- Endpoint: `GET /v1/device/ci-starts` **(docs/platform/pull-request-records.md "The comments end"; feature `ci_start_action`)**
  - Right: device:wg
  - Request → Response: → `{starts:[{id,repo,number,head_sha,checks,created_at}], cut}`: the open starts of checks of the workgroups the device is assigned to whose head is still the head of the open pull request.
    They come oldest first, at most 20 (one line of the runner's socket), none older than one hour, for its CI controller (`agent_runner.ci.starts`); read-logged `read.device.ci_starts`; while the switch is off the route does not exist (`404`).
- Endpoint: `POST /v1/device/ci-starts/{start}` **(docs/platform/pull-request-records.md "The comments end"; feature `ci_start_action`)**
  - Right: device:wg
  - Request → Response: `{outcome, reason}` (`taken` with reason null, or `refused` with `unknown_check`; another body `400`) → `{state}`: the one end of an open start of the device's workgroups whose head is still the head of the open pull request.
    It is one conditional update, so a start is taken at most once, also across restarts of the controller and between two controllers; the controller runs a start only after the hub confirmed its `taken`.
    The same end again by the same device answers its state and changes nothing (a lost answer recovers); another end of an ended start is `409 conflict` reason `ended`, of an open start whose pull request closed `not_open`, whose head was pushed over `not_the_head`, older than one hour `expired`; an unknown start or one of another workgroup `404 not_found`.
    Audited `pr.ci_start {event, state, reason, checks}` (actor the device); while the switch is off the route does not exist (`404`).
- Endpoint: `GET /v1/device/notices` **(ADR-1316 P4)**
  - Right: device:any
  - Request → Response: → `{notices:[{id,kind,session_id,prompt_id,text,line,covers}]}`: the open notices the calling device is to hand to sessions it runs, with the hub's text: the device writes no text (rule E-88).
    `kind` `monitor`: the notices of the owner's monitors to the owner's hosted orchestrator (ADR-940 §7), for the owners whose orchestrator's newest main session is live on the device.
    They are one prompt per session naming each task's number and its latest event (`text`, ending with the line that it is a notice of the platform), keyed by its newest notice (`id`); `covers` lists the newest undelivered notice of each task that the prompt carries.
    `prompt_id` is the same for every hand-over of the same notice (a UUIDv7 with the key's time and bits of SHA-256 over `monitor.notice:<id>`), `line` the sender line the device shows with it.
    `kind` `monitor` also carries the restart prompt of a monitor's main session the hub placed after a failed one (ADR-1495 §1), listed only to the device on which that session is live, after the orchestrator notices: `id` and `covers` the message (`hub.monitor_message`), `prompt_id` a UUIDv7 with the message's time and bits of SHA-256 over `monitor.restart:<id>`.
    The orchestrator's prompt also carries the owner's open dead-man messages (ADR-1495 §2, `hub.monitor_message` channel `orchestrator`: the dead-man alert and the test message) with the notices, in the order of their time, one line each: `Pass this message to the user word for word, nothing else: «<text>»`; their IDs are in `covers`, and the newest listed item, notice or message, is `id`.
    A message is never superseded: a notice of its task never takes its place, nor it a notice's.
    `kind` `coordinator`: the current job of the working mode `coordinator` (ADR-1417 §5) of each task whose newest main session runs on the device and has ended its turn (`idle`, `suspended`), while the job is not delivered: one prompt per job with the hub's text, `id` and `covers` the job's ID, `prompt_id` derived from the job and the session (as an auto-fix order's).
    The jobs of a task's open pull requests are listed one after another, each its own prompt (ADR-1417, addendum "Every open pull request").
    The hub gives a task one job at a time, so the listing holds at most one job of a task.
    The kind `coordinator` also lists the job `hand_back`: once for each open pull request the task takes part in and the hub gives no job for (ADR-1417, addendum "The hand-back").
    Its text names the pull request by its repository and number, or by the IDs of the task's operations on it when the hub cannot name it.
    `kind` `pull` (ADR-1517, only while the switch `open_pull_guard` is on): the undelivered orders `notice` and `start` of the guard of open pull requests whose session is the open task's newest main session, runs on the device and has ended its turn.
    Such an order is listed only while it holds: its pull request is open at the ordered head, carries no label `waits-for:<login>`, and its task is not in the working mode `coordinator`.
    A task in the working mode `coordinator` that handed this pull request back counts as a task without the mode here (ADR-1417, addendum "The hand-back").
    Each is one prompt with the hub's text, `id` and `covers` the order's ID, `prompt_id` derived from the order and the session.
    `kind` `supervision`: a wake of the hub's supervision of unfinished pull request work (ADR-1490 §3), listed for the task's newest main session on the device while it has ended its turn (`idle`, `suspended`).
    It is listed while the wake is the task's newest supervision row, was not delivered, is younger than a day and no input of a person came after it: one prompt per wake with the hub's text, `id` and `covers` the wake's ID, `prompt_id` derived from the wake and the session.
    `kind` `moved_target` (ADR-1316 P9b): the hub's answer to a main session whose turn ended with a moved target branch as its reason (ADR-497), ordered by the job `movedtarget.decide` (`hub.moved_target_event`), listed only to a runner of version 20 (`agent_hub.notices.moved_target.MOVED_TARGET_RUNNER`, the raise file `PR-1970.json`) or later.
    It is listed while the session is its open task's newest main session on the device, has ended its turn and began no turn after the reported turn ended, for six hours: one prompt per case with the hub's text naming the open pull requests, `id` and `covers` the case's ID, `prompt_id` derived from the case and the session.
    `kind` `early_stop` (#2194, only while the switch `work_through` is on): the hub's continuation of a main session whose turn ended early - with a question in plain text, an announced next step or open work it can do itself (`contracts/changes/EARLY-STOP.md`) - ordered by the job
    `earlystop.decide` (`hub.early_stop_event`), listed only to the device that reported the case while the session still runs there: only a runner that carries the change reports one, so no runner version gates the kind.
    Since #2310 the item names `turn`, the runner's number of the reported turn, when the report named one; the runner hands the continuation only while the session is idle at exactly that turn and holds an item without it (`contracts/changes/EARLY-STOP-TURN.md`).
    It is listed while the session is idle, its open task's newest main session, began no turn since the reported turn ended, is held by no urgency hold, and a person has neither stopped it nor interrupted its last turn since; the device hands it only to the idle session at that same turn.
    It is listed while the session is its open task's newest main session on the device, is `idle` and began no turn after the reported turn ended, within the moved-target answers' window (`agent_hub.notices.moved_target.LIST_WINDOW`, six hours): one prompt per case with the hub's text (the kind of the early stop, the principle "consistent with what exists, and professional" and
    the one form of a point only a person can do), `id` and `covers` the case's ID, `prompt_id` derived from the case and the session.
    The hub sends the hint `notice_now` when it orders a notice for a session of the device (the end of a watched turn, the sweep, a new or overdue job of `coordinator.sweep`, a notice of `openpulls.sweep`, a wake of `supervision.sweep`, an open restart prompt, a new dead-man message); the device also fetches with the conflict watch's tick (`events.TICK_S`); read-logged `read.device.notices`.
    A notice is new work: a device whose runner is below the minimum runner version (KONZEPT E-89, ADR-1299) is listed none, and the failover sweep continues its resting orchestrator session elsewhere.
    Such monitor work does not wait for the grace of a release (§4.6.5): the session moves at once.
- Endpoint: `POST /v1/device/notices/{id}` **(ADR-1316 P4)**
  - Right: device:any
  - Request → Response: `{kind,outcome,session_id,covers,code?}` → `{state}`: `delivered` delivers the notices of `covers` with the older undelivered notices of their tasks they superseded (audit `monitor.notice {notice_id, event, delivery_id, superseded}` per notice of `covers`).
    `held` (the session cannot take a prompt now) and `refused` (the guest refused it, with its `code`) change nothing: the notice stays listed (`state` `open`) and is never dropped.
    A notice no live orchestrator session of the calling device takes now, another `session_id`, an unknown notice, notices of several owners or a path outside `covers` `404`; a repeat changes nothing.
    A device below the minimum runner version still reports the outcome of a notice it was handed before.
    `kind` `coordinator` (ADR-1417 §5): `delivered` marks the task's current job delivered once (audit `task.mode_driver {mode, step}` by the device); `held` and `refused` change nothing.
    A job of another pull request of the task is marked the same way, and its audit row also names its `number` (ADR-1417, addendum "Every open pull request").
    `kind` `pull` (ADR-1517): `delivered` sets the order's `delivered_at` and `delivered_by` once, in any state of the session (it starts its turn with the prompt), audited `pr.unattended` with the step `delivered`; `held` and `refused` change nothing.
    An order that is not of the session and device, or whose session is no longer its open task's newest main session, is `404`; a repeat of a delivered one answers `delivered`.
    A job that is not the current job of a session the device runs is `404`, `covers` other than the job alone `400`; while another transaction holds the mode's row longer than 50 ms `503 unavailable` with `Retry-After: 1`.
    The current jobs of a task are those of its newest and of every other open pull request of it (ADR-1417, addendum "Every open pull request").
    `kind` `supervision` (ADR-1490 §3): `delivered` records the wake's delivery once (audit `task.supervision {event, reason, pulls}` by the device); `held` and `refused` change nothing.
    A wake that is not one of the session's on the device is `404`, `covers` other than the wake alone `400`; while another transaction holds the task's row longer than 50 ms `503 unavailable` with `Retry-After: 1`.
    The same answer comes while another transaction holds the global audit lock the write of `delivered` waits for longer than 50 ms, and nothing is written.
    `kind` `moved_target` (ADR-1316 P9b): `delivered` records the case's delivery once (audit `session.moved_target {case_id, step, reason, answers}` with the step `delivered`, actor the device); `held` and `refused` change nothing; an answer that is not the session's on the device is `404`, `covers` other than the case alone `400`.
    `kind` `early_stop` (#2194): `delivered` records the case's delivery once (audit `session.early_stop {case_id, step, reason, answers}` with the step `delivered`, actor the device); `held` and `refused` change nothing; a continuation that is not the session's on the device is `404`, `covers` other than the case alone `400`.
    A restart prompt (`kind` `monitor`, ADR-1495 §1): `delivered` stores the outcome once (`state` `delivered`); `held` and `refused` change nothing; a prompt whose session is not `session_id` live on the calling device `404`, `covers` other than the prompt alone `400`.
    A dead-man message in `covers` of an orchestrator prompt (ADR-1495 §2): `delivered` sets it `delivered` once, on its own (it takes no other message or notice); `held` and `refused` change nothing.
    Every stored outcome of a restart prompt or a dead-man message is audited `monitor.message {notice_id, channel, event, outcome, delivery_id}` (actor the device).
- Endpoint: `GET /v1/device/moved-target-rule` **(ADR-1316 P9b)**
  - Right: device
  - Request → Response: → `{version, patterns}`: the hub's moved-target text rule (`agent_hub.movedtarget.rule.RULE`, contracts/guest/objects.json `moved_target_rule`), a constant of the release.
    The device state names its version (`moved_target_rule_version`); a runner that holds another version fetches it and hands it to the main sessions it starts on a guest with the change `MOVED-TARGET-RULE`, which applies it to the final text of each turn and names only the rule's version (`session.state idle` `moved_target`, carried as the outbox audit `session.target_moved {rule, at}`).
    No statement; read-logged `read.device.moved_target_rule`.
- Endpoint: `GET /v1/device/early-stop-rule` **(#2194, only while the switch `work_through` is on)**
  - Right: device
  - Request → Response: → `{version, closing_sentences, question_sentences, patterns}`: the hub's early-stop text rule (its numbers say how many closing sentences are read and in how many a question counts; the guest holds only physical bounds) (`agent_hub.earlystop.rule.RULE`, contracts/guest/objects.json `early_stop_rule`), a constant of the release.
    The device state names its version (`early_stop_rule_version`, only while the switch is on); a runner that holds another version fetches it and hands it to the main sessions it starts on a guest with the change `WORK-THROUGH`, which applies it to the last instruction of a person and the final
    text of each turn without the lines `Open for a person: <what> | <why only a person can do it> | <link or command>` and `Other work worth doing: <what>` and names only the rule's version and the kind (`session.state idle` `early_stop {rule, cause}`, carried as the outbox audit `session.stopped_early {rule, cause, at, turn?}`, `turn` since #2310).
    The audit's `at` is the device time of that turn end's `idle` transition: the hub binds the case to exactly that transition and stores one case per turn end, and refuses a version of the rule it never wrote (`request_invalid`).
    No statement; read-logged `read.device.early_stop_rule`; while the switch is off the route does not exist (`404`).
- Endpoint: `POST /v1/device/auto-merge-attempts` **(ADR-695)**
  - Right: device:wg
  - Request → Response: `{ids:[uuid]}` (1–100: the auto-merge attempts the device holds rows of that are not reported yet, its oldest first) → `{settled:[uuid]}`: of the IDs asked, in the order asked and each once, those the hub no longer awaits - no pull-request link is `merging` with the attempt any more (`hub.auto_merge_state.attempt`, `agent_hub.automerge.store.settled`):
    the hub took its outcome (also when the answer of the report that carried it was lost), or the link waits for it no more (removed with its rows; its task's newest main session moved to another device, which reported the attempt).
    An attempt ID is never ordered again once its link left `merging` with it, so the answer is final; the device marks the rows of the named IDs reported, also without an outcome, and keeps the others (ADR-695 §10 point 2, `05-runner.md` §6.8: only a row the hub still awaits holds the wipe of a closed task).
    A plain read: nothing is stored, audited as an unchanged write (`request.write`)
- Endpoint: `POST /v1/device/loki/query` **(LOKI-01, ADR-775 §1, §4, §5)**
  - Right: device:session
  - Request → Response: `{operation_id, session_id, attempt, params}` (`attempt` 1–4, `params` of `loki.query`) → `{outcome:"ok", result}` or `{outcome:"failed", code, message, retryable}`: the hub runs one attempt of a session's `loki.query` with its own login at the log store.
    An operation that is unknown, not a `loki.query` of that session or not of the asking device is `404 not_found`.
    The hub refuses (`failed`, audit `loki.read` `denied`) an operation that is not `accepted`/`executing`, a session that ended or a closed task, a workgroup not released (`rights_denied`), a task with a session that has not ended outside the permitted provider families
    (an own `api_key` or `subscription` of the first program's family `claude` or the second program's family `openai`, `agent_hub.agents.combinations.LOG_PROVIDERS`, ADR-775 section 3 as amended on 2026-12-23; DFX access and every other family are outside),
    without a known one, resuming or holding an open claim of a start outside it (LOKI-02, `POST /v1/device/loki/claim`) (`rights_denied`),
    a hub without a login (`upstream_error`), parameters outside the rules (`params_invalid`), an attempt that ran already (`upstream_error`) and the bounds (4 at the store, 2 of a task owner at once, 20 of a task owner and 20 of a task per minute: `limit_exceeded`).
    Otherwise, in one transaction, it stores the attempt in `hub.log_query` and audits `loki.read` (outcome `started`, the time range, limit, direction and the SHA-256 of the query text);
    then it sends `GET {url}/loki/api/v1/query_range` (one total deadline of 20 s, no redirects, the answer read as a stream of at most 16 MiB - beyond: `upstream_error`), parses and shapes the answer in a worker thread, records the outcome and the number of entries and audits them in a second `loki.read` (`ok`/`failed`);
    before it relays an `ok` answer it checks the task's sessions again (ADR-775 §3): a session the hub by then knows to resume, run outside the permitted access or hold an open claim of a start outside it withholds the result - the answer is `failed` `rights_denied`, while the record and the second `loki.read` stay `ok` with the entry count, so `logs_read` stays set;
    the result passes through memory only.
    With its call to the log store inside the request and the deadline of 20 s, this route is an open call under rule [E-87](../KONZEPT.md#e-87) until the owner decides ([ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) sections 5 and 6).
- Endpoint: `POST /v1/device/loki/claim` **(LOKI-02, ADR-775 §3)**
  - Right: device:session
  - Request → Response: `{session_id, position}` (`position`: the device's outbox position at the claim) → `{granted}`: while the hub sends `outside_claims` in the desired state, the device claims a start or resume of its session on a model access outside the permitted one before it makes it.
    Under the lock of the log query's admission the hub answers `granted: false` while a log query of the task answered or is open (the session stays on the permitted access), else it records the claim (`session.outside_claimed_at`, `outside_claim_position`) and `granted: true`;
    the admission then counts the session as outside until the hub applies a transition of it that changes its state, other than `resuming`, that the device wrote after the claim (a resync report of the current state closes nothing) (an outbox item above `position`).
    A claim the hub does not answer is tried again by the start or resume (a start up to 4 times, a resume up to 10), never answered by a start outside.
    A session that is not the device's, unknown or ended is `404 not_found`
- Endpoint: `POST /v1/device/host/request` **(ADR-904 stage S4a, §4 and decisions 5 and 13)**
  - Right: device:session
  - Request → Response: `{operation_id, session_id, attempt, wait_seconds, params?}` (`attempt` 1–4, `wait_seconds` 0–300 as the session asked;
    `params` with the first ask of an attempt: the whole parameters `{operation_id, type, params}` sealed by the device under the workgroup key, kind `host.params`, held only in the hub's memory until the bridge takes the request - owner decision of 2026-12-12;
    an admission without them, or with an envelope that does not name this request, is `upstream_error` and nothing ran) → `{outcome:"ok", answer}` (the bridge's sealed answer from the hub's memory, which the device verifies as the task owner's answer to this operation and opens;
    after a restart of the hub `upstream_error` with the reason `answer_lost`: it ran, check its effect - a request answered before the owner decision of 2026-12-12 gets the answer its row still holds, E-66), `{outcome:"failed", code, message}` (never retryable: a host operation runs at most once) or `{outcome:"pending"}` (the hub held the request up to 20 s;
    the device asks again with the same body): one attempt of a session's `host.exec` or `host.file` (since stage S4b also `host.applescript` and `host.browser.*`); the sealed `operation.params` event holds only the parameters' stored form (§10 "Stored forms").
    An operation that is unknown, no host operation of that session or not of the asking device is `404 not_found`.
    The hub decides every use (`agent_hub.hostbridge.service.admit`, audit `host.use` `denied` with the code): another attempt of an operation that has a request (`rights_denied`), an operation not `accepted`/`executing`, an ended session or a closed task (`rights_denied`), a workgroup the task owner did not release the bridge to,
    or one outside the owner's private organization or with another writer (`rights_denied`, decision 13), a session on a device that is no own device of the task's organization (`rights_denied`, decision 5), a bridge that is not connected while `wait_seconds` is 0 (`host_offline`, naming when it was last seen), more than 4 open requests of the owner (`limit_exceeded`).
    An admitted request (audit `host.use` `started`) that the bridge does not take within 30 s, or within `wait_seconds` when the session asked to wait, ends `host_offline`; while it waits for a bridge that is not connected, the task owner gets the notification `host.waiting` (stage S4b, section 4.9: in the app and as a push notification, naming only the operation);
    one it took and does not answer within 900 s ends `timeout`; it is never queued for later.
    With its hold of up to 20 s (`agent_hub.hostbridge.routes.HOLD`) this route is an open call under rule [E-87](../KONZEPT.md#e-87) until the owner decides ([ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) sections 5 and 6).
- Endpoint: `POST /v1/device/pr-involvement` **(ADR-650)**
  - Right: device:session
  - Request → Response: `{session_id,operation_id,epoch,tag,role,sealed,pull?}` → `{replayed}`: a succeeded operation of the session - a main session or a subagent - touched the pull request of the opaque tag (`agent_hub.contexts.involvement`): rights as for `POST /v1/device/pr-links`, the epoch one of the workgroup (`400` at `/epoch`);
    the operation must be known with its end (`404 not_found` otherwise, so the runner retries while it is on its way), the session's and `succeeded` (`400` at `/operation_id`), and its type must allow the role (`created` or, when it found the pull request open already, `adopted` - `github.create_pull_request`, `pushed` - `github.push`, `rebased` - `github.rebase`,
    `resolved_conflicts` - `github.merge_base`, `commented`/`reviewed` - `github.comment`, `reviewed` - `review.verdict`, `updated` - `github.update_pull_request`, `merged` - `github.merge`, `read` - `github.get_pull_request`/`list_commits`/`list_reviews`; `400` at `/role` otherwise).
    The row takes the operation's ID, the session's task and the hub's time of the operation's end; the same row again (also sealed anew) is `replayed`, the ID with another tag or role `409 id_conflict`; audit `pr.involved {epoch, role}`.
    **ADR-608 amendment of 2026-12-12:** a new row of `created`, `adopted` or `resolved_conflicts` for a tag no link names yet links that tag to the session's task with the row's sealed body, as the device's `POST /v1/device/pr-links` would (audit `session.pr_linked {epoch}`, the task's attention record and its `task` frame), so the conflict watch assigns it;
    a tag linked already, to whichever task, stays as it is.
    **PR-LINK-SAME:** the optional `aliases` mark the pull request's links with the oldest one as for `POST /v1/device/pr-links`, for a new row and a replay alike.
    **ADR-1137 §6:** the body may carry `pull {repo, number}` (`repo` `owner/name`, `number` 1–2147483647), the pull request in the clear, which a device sends only for a repository of `GET /v1/device/core-repos`;
    for a session of the organization of `AGENT_HUB_CORE_REPOS_ORG` and a repository the hub lists (`core_repo`, not unlisted) the hub writes, with a new row and in its transaction, the task link `core_pull_task` (the row's ID, task, session, operation, role and time, `source` `operation`; `agent_hub.pulls.tasks.link_operation`; a replay writes none);
    a `pull` of a session outside that organization (or on a hub without it) is refused `400 request_invalid` at `/pull` before anything is stored, so a device that breaks another organization's opaque tag is visible;
    a `pull` of a repository not or no longer listed is stored nowhere and changes nothing else.
    The responsible task of a core pull request (`agent_hub.pulls.tasks.responsible`; the routes of ADR-1137 §7 join the same rule, `responsible_join`, into their one statement) follows the rule of ADR-1137 §6 (the owner's requirement of 2026-12-14, point 3) with the conflict watch's working roles:
    the open task of the newest `created` row (`via` `created`), else the newest open task with a row in `watch.WORKING_ROLES` (`working`; a `read` row alone never counts), else the closed creator (`created_closed`), else the title's task (`title`), else none
- Endpoint: `GET /v1/device/core-repos` **(ADR-1137 §6)**
  - Right: device:wg
  - Request → Response: → `{org_id,repositories:[owner/name]}`: the organization of `AGENT_HUB_CORE_REPOS_ORG` and the core repositories the hub lists for it (`core_repo`, not unlisted, with a name; lower case, sorted) for a device assigned to a workgroup of that organization; `org_id` null and an empty list for every other device or without that organization (`agent_hub.pulls.tasks.device_list`).
    The device adds `pull` to `POST /v1/device/pr-involvement` only for a row of an operation of that organization and one of these repositories (the hub decides, E-76); a row of another organization stays opaque.
    Read audit `read.device.core_repos`
- Endpoint: `GET /v1/device/core-pulls/{owner}/{name}/{number}?session=<id>` **(ADR-1417 addendum of 2026-12-21)**
  - Right: device:wg
  - Request → Response: `session` (the device's session whose operation reads) → `{kept:true,pull:{number,title,state,draft,head:{ref,sha},base:{ref,sha},mergeable,ci,as_of}}` or `{kept:false,reason}`.
    One pull request of a core repository as the hub's reader keeps it (`agent_hub.pulls.device_pull`), for a session of the core organization placed on a device assigned to a workgroup of that organization (a session of another organization gets `not_core`, as `pulls.tasks.check_pull`).
    `kept` only while the repository's reader is `ok`, the newer of the row's read and the repository's last complete reconciliation (`as_of`) is at most 120 s old, an open pull request has GitHub's merge state of its current head, and the session's task has no write running or finished after `as_of` less 5 s.
    `reason` `not_core`, `session`, `reader`, `not_kept`, `stale`, `mergeable` or `written` otherwise; the device then reads GitHub as before (a brief `github.get_pull_request`, `agent_runner.github.hubpull`).
    A malformed owner, name or number is `404 not_found`, a missing or malformed `session` `400 request_invalid`.
    Read audit `read.device.core_pull`

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), step P7): a
> runner device of the platform no longer holds the workgroup key, so it cannot tag, seal and register pull-request
> links (`POST /v1/device/pr-links`) or involvement rows (`POST /v1/device/pr-involvement`), nor open links with
> `GET /v1/device/pr-links/…`; who does that from P7 is open decision D-538-3 (recommendation: the central executor,
> whose reports these endpoints then accept like the outcome reports).
> The rows above describe the state built today.

Outbox item kinds and their effect at the hub (closed list `contracts/enums/outbox-item-kinds.json`; credentials, operation registrations and device responses use their own endpoints, never the outbox):

- `item_kind`: `event`
  - Body: `{event}` (device-authored kinds)
  - Effect: append (E1–E9)
- `item_kind`: `session_transition`
  - Body: `{session_id,state,reason,at,agent_version?,model_access?,model_id?,claude_session_id_present?,vm_id?,restored_object?}`
  - Effect: session row + transition + task derivation + SSE; `vm_id` (from `vm_ready` on, ADR-075) sets `session.vm_id`; `restored_object` (only with state `failed` and reason `sandbox_failed` or `agent_start_failed`, only to a hub whose device state sends `restore_reports`):
    the checkpoint the failed start had restored before the restored agent ran - the hub records it in `context_start_failure` (`agent_hub.contexts.start_failures`).
    A failure at the step `model` (`details.step` of its `session.status` event) names none, also after a start set up again: it is decided before the request reaches the guest (decisions/CLI-355.md decision 9, amendment of 2026-12-23).
    ADR-631 (only to a hub that sends `capacity_move`, or `queue_move` for a release the hub asked for a stuck work VM start, ADR-953): reason `device_short` with `stopping`/`stopped` for a session the device released or cut for a move;
    a third form `{session_id,state:"stopping"|"stopped",reason:"device_short",at,cut:true,prompt_event_id}` for the `stopping` and the end of a session whose waiting turn was cut (`cut` and `prompt_event_id` required there and allowed nowhere else) - the hub records the cut from it, also after its timeout, and the next session repeats `prompt_event_id` (§4.6.5);
    `jobs` (boolean, only for a child placed on this device for a parent on another device, `parent_elsewhere`): whether a job runs in one of the child's work VMs, sent with every change - the hub keeps the parent's task on its device while it is true and the child has not ended, also while the child is idle
- `item_kind`: `session_release` **(ADR-631)**
  - Body: `{session_id,outcome:"releasing"|"cutting"|"busy",at,requested_at,prompt_event_id?}` (`prompt_event_id` exactly with `cutting`; `requested_at` the request's own, echoed)
  - Effect: the device's answer to `sessions[].release` of the device state, once per request (`requested_at`; the hub takes no answer to an earlier request for the current one), only from the device the session runs on (`404 not_found` / `403 forbidden`):
    `releasing`/`cutting` - the session is `stopping` with `device_short` and ends `stopped` with it, its end creates the next main session of the move unless a person asked to stop the session (§4.6.3); `busy` - the mark is cleared, the held-back prompts and operations go to the session as before; a late `releasing` or `cutting` after the timeout is handled like one in time
- `item_kind`: `child_prompt` **(ADR-631 §7)**
  - Body: `{operation_id,session_id,step:"routed"|"accepted",at}` or `{operation_id,session_id,step:"refused",code,at}` (`code` an operation error code, exactly with `refused`)
  - Effect: `routed` from the device the parent session runs on, for its `subagent.instruct` or `subagent.stop` to its child on another device while the operation is `accepted` or `executing` (another device `403 forbidden`; an unknown operation or session `404 not_found`;
    another type, a child on the parent's device or a refused or ended operation `request_invalid`): the hub lists the instruction to the child's device (`child_prompts`) or stops the child; `accepted` from the child's device once it handed the instruction over: listed to the parent's device (`remote_children[].accepted`);
    `refused` from the child's device when it can never hand the instruction over (`not_found`: the child ended; `upstream_error`: its guest refused it; `timeout`: its `operation.params` did not reach the device in time; the first answer counts): listed to the parent's device (`remote_children[].refused`), which fails the operation with `code`;
    for `accepted` and `refused` another device `403 forbidden`, an unknown operation or session `404 not_found`; `hub.child_prompt`
- `item_kind`: `vm_state`
  - Body: `{vm_id,wg_id,state,golden_version,cpus,memory_mib,disk_gib,at,upgrade?,replaced_by?}`
  - Effect: `vm` row; `upgrade` (absent: unchanged, `null`: current) is the switch status of an outdated workgroup VM (`holds[]`: `{reason,session_id?,since,checkpoint_at?}`, `checkpoint_at` only with `checkpoint_impossible`, HOT-24) and `replaced_by` names its successor on the `deleted` report – the hub moves a workgroup default or task choice of the old VM to it (ADR-093 §3);
    for a device that did not announce `vm.choice` (one VM per wg and device): `assigning`/`running` with a wg sets `session.vm_id` of the device's open sessions of that wg (a `session_transition` of an open session without VM takes it too)
- `item_kind`: `access_refused` **(new, ADR-818 §5)**
  - Body: `{session_id,seq,reason:"not_released"|"sealed_use"|"record_invalid"|"token_expired"|"unreadable"|"missing"|"order_invalid"|"model_not_served"|"logs_read"}`
  - Effect: the runner's own check refused the access order `seq` of a session, so it provisioned nothing for it and takes no other access in its place (`logs_read`: an order of DFX access for a task that has read production logs, or whose claim the hub refused, ADR-775 §3 - the hub keeps no limit for it and only decides again; `device:session`;
    an unknown session or an order the hub never made `404 not_found`, a session of another device `403 forbidden`): the hub keeps the refusal as a limit `runner_refused` with the reason in `hub.access_limit` - the access the order named is none on that device for 300 s, for a record only while its version is the refused one;
    another device may still be ordered it,
    except the organization's record of a further program, which a refusal by a central executor that serves the session's relay bars for the sessions that relay serves (`access.org_program_step`, ADR-1882 decision 4) - and decides again for that session at once (`hub.session_access`, `hub.access_decision`, trigger `refusal`); a new order is announced with the hint `reconcile`
- `item_kind`: `access_observation` **(new, ADR-818 §6)**
  - Body: `{session_id,seq,status:"401"|"403"|"402",record_version?,at}`, `{session_id,seq,status:"429",retry_after?,at}` (`retry_after`: FIX-02 amendment 2026-12-11, only to a hub with `model_fallback.api` ≥ 4: the provider's `Retry-After` in seconds) or `{session_id,seq,status:"model_not_in_plan",model,at}`
    `record_version` (ADR-818 §6 amendment 2026-12-14, only to a hub with `model_fallback.api` ≥ 5 and only for a further subscription): the record version the session's gateway held when the guest journaled the answer, 1 to 2^31 - 1.
  - Effect: what the gateway of a session observed of the model access of its order `seq` (`device:session`; an unknown session or an order the hub never made `404 not_found`, a session of another device `403 forbidden`): kept in `hub.access_observation`;
    the hub keeps the limit it makes in `hub.access_limit` (`agent_hub.models.limits`: 3 × `429` within 300 s without a success use an access up for 900 s; a counted `429` whose `retry_after` is longer than those 300 s uses it up until `at + retry_after` at once; a `401`/`403` blocks a subscription of the organization (a record in the version it names) until a new login,
    a newer reading of the file or, for a record, until its current version is shown to work after the block (a confirmed block only by a new version);
    a `429` defers it 300 s for new placements; 60 s of grace after the order; one act per session within 600 s; a refused model for 6 h; the `402` of a per-device DFX key for 120 s) and decides again for the live sessions on a limited access (`hub.session_access`, `hub.access_decision`, trigger `observation`).
    A `401`/`403` of a further subscription that names another version than the record's current one blocks nothing and is no act of the session (an older one: a token a later write replaced; a newer one: a version the hub does not hold yet).
    One that names the current version blocks nothing while the record was written within 180 s before the refusal or after it, and later blocks that version, which the record's next version ends.
    A `401`/`403` without a version, of a subscription record written within 60 s before the refusal or after it, blocks nothing (the request may still have carried the token its renewal revoked).
    A `429` of an owner's own subscription names no version: while the owner's record was written within 60 s before it or after it it counts for nothing, so a late `429` of a former login never marks a new one (ADR-818 §6 amendment 2026-12-17).
    A new version of an owner's own subscription ends its `exhausted` marks (`ended_by` `version`) unless the hub can tell it is a login of the same account, a device's renewal or an upload naming the account the current version was named with (ADR-818 §6 amendment 2026-12-17).
    Only the stored naming of the current version's upload makes the next upload of that account the same login: a measurement of that account leaves it, a measurement of another account replaces it, and an upload replaces a stored naming also when its time is ahead of the hub's (ADR-081 §8 amendment 2026-12-18).
    The 60 s of grace after the order do not hold for a `401`/`403` of a session whose earlier orders named no other access and were all carried out, a first placement above all (`limits.Observed.before`, ADR-818 §6 amendment 2026-12-17).
    A success is taken from the `usage` item of a session (output tokens).
    The block of a record of the organization ends by itself (`ended_at`, `ended_by`) at a readable `quota` reading of the record, or at a `usage` item with output tokens and `at` of a session whose order in effect at `at` named the record, that comes after the block and after the record's current version was written.
    After such an end the record is on probation until a `usage` item with output tokens of a request made after the end, at most for 24 hours: one session at a time is placed on it, a further one 600 s after the newest such placement.
    A block made within 24 hours after an earlier block of the same record version was ended, by a reading or a success, is confirmed when the refused session ran on an order the hub made since that end: only a new version ends it.
    A refusal of a session on an older order, which may still carry a token a renewal revoked, makes an ordinary block that the next reading ends.
    An answer the gateway gave itself (its usage record carries `gateway_refusal`, such as the turn gate's `403` or the budget's `429`) is no observation and is never sent.
    A runner that announced `model.access_order` sends the item, only to a hub with `subscriptions.api >= 6`; a new order is announced with the hint `reconcile`
- `item_kind`: `operation_transition`
  - Body: `{operation_id,state:"executing"|"succeeded"|"failed"|"expired",error_code?,retryable?,result_event_id?,at}`
  - Effect: operation row + transition + dedupe slot release on failure
- `item_kind`: `usage`
  - Body: `{session_id,delta:{requests,input_tokens,…,cost_micro_usd},cost_basis,context_used_tokens,context_window_tokens,last_provider,model?,access_origin?,at?,triggered_by?}`
  - Effect: `usage_counter` += delta; token charge (`12-billing.md` §4)
- `item_kind`: `quota`
  - Body: `{owner_id,windows:[{window,used_percent,resets_at,severity}],fetched_at,account_ref?}` (`account_ref`: the account behind the measured token, only to a hub with `subscriptions.api >= 3`; HOT-39, ADR-081 §8) or `{owner_id,unavailable:true,fetched_at}` (the usage endpoint refused the token, KOR-05); either form may carry `need:{cause,blocker}` (only to a hub with `subscriptions.api >= 4`;
    SUB-NEED, 05-runner.md §10.6a): kept in `subscription_need` for the record (the further subscription, else the owner's primary record), a new `blocker` notifies the owner (`subscription.attention`), a report without it that is not older clears it; with `subscription_id` (KOR-69, only to a hub whose state carries `subscriptions.api`) the reading of that further subscription
  - Effect: `quota_snapshot` (an `unavailable` report deletes the owner's rows with `fetched_at` ≤ its own; they stay in `row_history`, E-66); with `subscription_id`: `subscription_quota` of that record (newer fetch wins; a gone or primary record drops it)
    An `unavailable` report of the owner's own subscription ends no limit, but the hub decides again for the sessions that wait on it, since the windows of a former login no longer hold them (ADR-818 §6 amendment 2026-12-17).
- `item_kind`: `metrics`
  - Body: `{samples:[metric sample]}` (1 to 1000 samples naming at most 256 distinct work VMs, WORKVM-CAP; more is
    `request_invalid`)
  - Effect: `metric_sample`; every `workvm` sample is checked with the session it names, and a work VM stays with the
    device and session of its newest stored sample, else of its first sample in the item: a sample naming an unknown
    session is `404 not_found`, a foreign one `403 forbidden` (the item is refused), another session of the device or a
    work VM of another device is dropped (`agent_hub.outbox.handlers_metrics`)
- `item_kind`: `job_memory` **(JOB-TIMELINE)**
  - Body: `{job_id,run_id,workvm_id,session_id,started_at,ended_at,interval_ms,step_ms,peak_bytes,oom_kills,samples}` (the memory and CPU timeline of one ended job of a work VM;
    its session runs on the device, or for a CI check's job is a session of an assigned workgroup that registered the pull request, as for a `workvm` sample; no device reports a job of another device's session, since no run is handed, ADR-631, addendum of 2026-12-12)
  - Effect: `job_memory` (the first report of a job counts)
- `item_kind`: `orchestrator_claim` **(ADR-320 §4)**
  - Body: `{session_id,pairing_id,claim:"claimed"|"missing",kept,outcome,at}` (`outcome`: an error code of the last restore the hub ordered, or null)
  - Effect: the claim of the session's active orchestrator in the session's VM as the device measured it (`device:session`: an unknown session `404 not_found`, one of another device `403 forbidden`;
    a pairing that is not the session's active orchestrator, a report older than the stored one, or a report of a session that has ended - `stopped` or `failed`, whose parked orchestrator only a takeover moves on, ADR-940 §7 amendment of 2026-12-22 - changes nothing): stored as `hub.agent.vm_claim` - `claimed`, `missing` (kept:
    the hub lists `orchestrators` step `restore`, hints the device `session.orchestrator` when the report makes it list one, and the hosted orchestrator's status is `connecting`) or `lost` (missing with nothing kept, or still `missing` after `RESTORE_BOUND_SECONDS` = 1800 s of ordered restore,
    counted only while the session is `working` or `idle` from the later of the hub's time of the first `missing` report and the session's last resume, `vm_claim_missing_since`; a paused session is never revoked by the bound: the agent is revoked `session_ended`, its streams closed, the device hinted `session.orchestrator`;
    without a further report the hub's job `agents.restore_bound` does it, and the same job revokes a parked orchestrator of the hosted orchestrator whose session ended and that no next main session took over within `TAKEOVER_BOUND_SECONDS` = 86400 s);
    the device view `GET /v1/device/sessions/{id}/orchestrator` names the stored claim as `pairing.claim` (`11-agent-access.md` §11)
- `item_kind`: `relay_key` **(ADR-538 §3a)**
  - Body: `{session_id,boot_key,at}` (`boot_key` b64u of 32 bytes, the public boot key the session's guest named in its newest start or resume answer; sent by a runner that announced `model.relay`)
  - Effect: for a session that runs on the reporting device (`device:session`; an unknown session `404 not_found`, one of another device `403 forbidden`, a malformed key `params_invalid`): appended to `hub.relay_key` with the device and `at` (no later than the hub's time), never changed or deleted (E-66); the newest row of a session counts (`agent_hub.central.relay.record_key`);
    a key that is new for the session (another device or another key than its newest row) hints `reconcile`, after the commit, to the online valid central executors that serve the relay (`executors_to_tell`), so they seal its grant at once (§4.16a)
- `item_kind`: `central_channel` **(ADR-538 §4b point 3, step P4)**
  - Body: `{url,at}` (the URL of the central executor's archive channel, its setting `ARCHIVE_URL`: `https`, printable ASCII, at most 2048 characters; sent by a central executor to a hub whose `central.api` is 3 or more, once per URL and daemon start, `agent_runner.central.channel`)
  - Effect: accepted only from a valid central executor (any other device `403 forbidden`): stored as routing metadata of that executor, appended and never changed or deleted (E-66); the newest row per executor counts and is named in `channel` of the answer of `POST /v1/device/central-checks/route` and of the entries of `central.transfers` (§4.16a)
    The row of `hub.central_channel` keeps `at`, no later than the hub's time (`agent_hub.central.channel`).
- `item_kind`: `audit`
  - Body: `{action,result,task_id?,session_id?,target_kind,target_id,detail}` (closed list `contracts/enums/outbox-audit-actions.json`: `hook.denied`, `read.session.<tool>`, `ping.delivered` (for a hub ping, `whiteboard.entry`, also marks the `session_ping` row delivered;
    the runner's own `subagent.finished`/`operation.finished` pings are audited without a hub row, KOR-07), `session.prompt_refused`, `model.provider_outside_allowlist`, `runner.inbound_rejected`, `runner.log_rollback`, `runner.log_fork`, `runner.alert`, `session.context_restored`,
    `session.context_fallback` (both also set `context_restore`/`context_reason` on the main session and send its `session` frame, §4.6.3))
  - Effect: audit row
- `item_kind`: `wrap`
  - Body: `{wrap}`
  - Effect: as `POST /v1/device/wraps`
- `item_kind`: `runtime`
  - Body: `{session_id,vm_id,vm_kind:"session"|"work"|"ci"|"mac",size,from,to,runtime_ms,triggered_by?,cpus?,memory_mib?,disk_gib?}`
  - Effect: runtime charge of a platform device (`12-billing.md` §4); `triggered_by` (KOR-46): the person of the consumption, null when unknown; from `billing.api` 2 every device sends it and `reservation_counter` records the reserved capacity (`cpus`, `memory_mib`, `disk_gib` of the VM) for the USD equivalent at the market price of its time (ADR-477 §7);
    at most one hour per item: `to - from` ≤ 1 h (the runner sends a longer gap in pieces), a longer interval is refused `request_invalid` (ADR-1010 §4: it bounds the hour rows of `hub.cost_hour` one item writes)
- `item_kind`: `operator_quota`
  - Body: `{at,subscriptions:[{name,state,readable,windows,limited_at,until,fetched_at}]}` (≤ 64; platform devices only; a runner that obeys access orders sends `state` `usable` or `ignored` and `limited_at`, `until` null - the other states are accepted from a runner before ADR-818, below)
  - Effect: `hub.operator_quota` (the newest snapshot of the device; ADR-081 §6)
- `item_kind`: `dfx_key_state`
  - Body: `{issuer}` (platform devices only; target of [ADR-538](../adr/538-a-runner-is-only-hardware.md), rule [E-62](../KONZEPT.md#e-62), P3: central executors only, never a runner device)
  - Effect: `hub.dfx_issuer` (ADR-081 §7)
- `item_kind`: `dfx_key_issued`
  - Body: `{request_id,org_id,device_id,key_ref,envelope}` (from the elected issuer)
  - Effect: `hub.dfx_key` (the envelope as an opaque string)
- `item_kind`: `dfx_key_usage`
  - Body: `{key_ref,org_id,device_id,spent_micro_usd,at}` (cumulative; from the issuer)
  - Effect: booking of the difference (`12-billing.md` §4a)
- `item_kind`: `session_wait`
  - Body: `{session_id,wait_until:time|null,dfx_choice,cause?,at}` (without `cause`: the model-quota wait of a session in any live state, also a new main session in its start chain, `null` ends it - only from a runner before ADR-818, accepted for compatibility (below): the hub writes that wait itself;
    `cause:"github_quota"`, HOT-52, only to a hub with `model_fallback.api` ≥ 3: instead the earliest end of the GitHub quota waits of the session's operations; `cause:"model_retry"`, FIX-02 amendment 2026-12-11, only to a hub with `model_fallback.api` ≥ 4: instead the time the platform continues by itself the turn a model rate limit, an overload or a server error ended, `null` once none is due)
  - Effect: the session's wait (newest by `at`, only from the device the session runs on); a main session with a wait gives the task `quota_wait` / `quota_choice` (ADR-081 §§3–5); a GitHub quota wait of a live session gives it `working/github_wait`, a continuation of a live session `working/model_retry` (each kept apart, `hub.session.github_wait_until` / `retry_wait_until`; neither holds a prompt)

A hub that decides the model access (`subscriptions.api` ≥ 6, ADR-818 §6) writes the model-quota wait of a session
and the audit `session.model_switched` itself, with the access order it makes (`agent_hub.models.moves`): a runner
that obeys the orders sends neither the model-quota `session_wait` nor an audit item with that action (the GitHub
quota wait, `cause:"github_quota"`, and the continuation after a model error, `cause:"model_retry"`, stay the
runner's).
The hub also writes the audit rows of the urgency rule itself (ADR-1148 §8; actor `hub`, with the task and the session, no outbox item).
`session.urgency_held` `{urgency, threshold, variant, free_percent}` is written when it holds a main session, `session.urgency_released` `{cause, free_percent, held_seconds}` when it releases one (`cause`: `figure`, `urgency`, `no_figure`, `switch_off`, `access`, `quota_wait`, `ended`, `open_pull`).
`figure` is the figure at the threshold of the task's current urgency after the minimum hold; `urgency` is a raise whose threshold the figure reaches, in the decision made for that change, or a task that is `urgent` (ADR-1148 §3).
`open_pull` is a session whose task works on an open pull request that waits for no person while the switch `open_pull_guard` is on (ADR-1517 §6).
`switch_off` is written by the job `urgency.sweep` for every open hold of a live session while the switch `urgency_quota_pause` is off, or by a decision that meets an order still held then (ADR-1148 §9).
The audit chain holds no fractions: `threshold` is an integer, `free_percent` is text with two decimals, cut off (`"5.99"` for 5.999, so a figure below its threshold never reads as the threshold), null in a release where the hub read no figure, and `held_seconds` an integer.
No figure is read for the causes `no_figure`, `switch_off`, `access`, `quota_wait` and `ended`, and for `urgency` of a task that is `urgent` now; a raise to `low`, `normal` or `high` carries the figure, as `figure` and `open_pull` do.
The continued turn after a release keeps the runner's audit `session.continued` with the cause `model`.

**Accepted for compatibility, no longer current** (ADR-818 §7 and §14 step 5: an old runner towards a new hub).
A
runner that obeys access orders (feature `model.access_order`) has no choice, no limit and no wait of its own and
never sends the following forms; the hub still takes them from a runner before ADR-818, and nothing is removed from a
contract: the model-quota `session_wait` (an item without `cause`), the audit item `session.model_switched` from a
runner, `limited` of `quota`, and in `operator_quota` the states `exhausted`, `blocked` and `deferred` and any
`limited_at` or `until` other than null (such a runner sends `usable` or `ignored`, and null).
The limits of an
access are the hub's own (`hub.access_limit`), made from `access_observation` and the readings.

ADR-081 also adds the optional `limited:{at,until,readable}` to `quota` (stored in `hub.quota_limit`; only a runner
before ADR-818 sends it, above), the optional
`wait_until` and `dfx_choice` to `session_transition` (not `failed`) with the reason `model_quota_exhausted`, and the
outbox audit action `session.model_switched` `{from_access,to_access,from_model,to_model,cause,until}` (access values
`subscription`, `operator`, `api_key`, `platform`); the hub then notifies the task's owner with the notification kind
`model.switched` (`ref` = `<from>:<to>:<until or empty>`, the same access values).
HOT-26 adds the cause `renewed`
(a refused access continued on its renewal; `until` null; sent only to a hub with `model_fallback.api >= 2`), for
which the hub creates no notification, and the cause `model_unavailable` (a session waits because no subscription
with access to its model is free; the model on both sides, `until` null; same gate), which notifies like a switch.

HOT-28 adds the outbox audit action `session.continued` `{cause: credit|model, continuation_id, triggered_by}` (target
the session): the runner handed a session the continuation it writes itself for a turn it interrupted (a credit pause
or a model pause); `continuation_id` is the ID of the continuation prompt, `triggered_by` the acting user of the
interrupted turn the continuation keeps (null: that turn had none, or that person no longer writes in the session's
workgroup when the continuation is stored, ADR-070 addendum).
An older hub refuses the unknown action for that
one item.
HOT-41 renamed the key `prompt_id` of HOT-28 to `continuation_id`: the audit chain refuses every detail key
that names plaintext such as a prompt; a hub that still receives the old key refuses only that item.

ADR-433 adds the outbox audit action `session.skills` `{outcome: loaded|failed, origin: org|wg, sha, setting, skills,
error}` (target the session): the organization's skill set of one start of the session - the commit it was pinned to,
the ID of the `settings.skills` event that named the source and the number of skills, or the `skill_error`; never the
source itself.
A stored row with the outcome `failed` notifies every admin of the session's organization
(notification kind `skills.failed`, `ref` = `skills:<setting or empty>:<error>`, not again while the same one is
unread).
An older hub refuses the unknown action for that one item.

A content refusal of one item never fails the push: besides a `HubError` below 500, a body outside its model, a model
refusal of one of its values, a value the database refuses as data and an audit row of the item that the audit chain
refuses reject that item with `request_invalid` and its `outbox.rejected` row; the sequence continues (HOT-41).
A
failure of the hub's own state (for example a stored price list or log entry that does not parse) is no content
refusal: it fails the push, which the runner retries, and the item is not rejected.

Processing is strictly in `origin_seq` order.
Rule set (pattern of the legacy `/sync/push`): `origin_seq` must
be `last+1` (`409 origin_seq_gap` with `detail.expected`; a runner that no longer holds `detail.expected` – it
prunes acknowledged items after 1 h, the hub was restored from an older export – confirms the hub's position with
`GET /v1/device/state`, renumbers its remaining items to follow it and reports the lost ones as `runner.alert`
`outbox_items_lost`, `05-runner.md` §2.3, KOR-10); an already stored `origin_seq` with identical body →
`replayed`; different body → `409 origin_seq_conflict` (fatal for the runner: stops syncing, raises an alert;
except a short lost tail after a power cut, which the runner repairs by taking the hub's position and reporting
`runner.alert` `outbox_conflict_recovered`, `05-runner.md` §2.3, HOT-25),
except that an item never stored before may be resent with new bytes after `reseal`.
An `event` item whose only
failure is E6 (`epoch_stale`) gets `status:"reseal"`; processing of the batch stops there (`acked_through` =
previous item) and the runner re-seals it with the current epoch.
Before any other step the hub locks the work VMs of the batch's new `metrics` items that have no newest row within the
raw retention, without waiting (WORKVM-CAP, `agent_hub.outbox.process.claim_workvms`); the batch ends before the first new item that names a work VM another push
holds now, or that would take the batch over 256 distinct work VMs (the first new item is always taken): `acked_through`
= previous item and no result for it or a later item, as after a reseal, and the runner pushes the rest from there.
An item rejected for content reasons (e.g. `kind_not_allowed`) is acknowledged with `status:"rejected"` and
logged; the sequence continues (a poison item must not block the stream).
A `session_transition` the session state
machine refuses also names the hub's state of the session (`state`, HOT-44); the runner logs both states and then
reports the session's full current state, a `session_transition` with `resync:true`, which the hub takes from every
state that has not begun to end (not `stopping`, `stopped`, `failed`).
Hub and runner allow the same transitions,
the table of `contracts/enums/session-states.json`.
The runner never sends an event it
cannot seal: such an event and the later items of its scope wait in a runner-side scope queue and are numbered only
once they can be sealed, so `origin_seq` stays gapless and other scopes are not held back (`05-runner.md` §2.3,
ADR-047).

### 6.2 Device WebSocket (`GET /v1/device/ws`, signed upgrade request)

The WebSocket stays open while the device is connected, so it is an open call under rule [E-87](../KONZEPT.md#e-87) until the owner decides ([ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) sections 5 and 6); so are the terminal and remote screen WebSockets of the hub.

The upgrade request may carry the header `Agent-Features: <feature>[,<feature>…]` (not signed, not a query parameter:
an older hub ignores unknown headers but refuses unknown query parameters).
The hub replaces `device.features` with it
on every connection; a runner whose feature set changes while connected (its login program installed or removed,
`login.cli_missing`, 05-runner.md section 2.3) ends the connection after its next heartbeat and announces the new set
with the next one.
`log.admit` (ADR-060): the runner verifies `admit` and `user_certify`/`user_decertify`; an
`admit` batch is refused with `409 peer_outdated` (`detail.devices`) while an active device of the org lacks it.
It carries `Agent-Runner-Version: <version>`, the runner version of the runner's release (a whole number from 1, no sign, no leading zero; KONZEPT E-89, ADR-1299).
The hub stores it on every connection in `device.runner_version`; a missing or malformed header stores none, which counts as below every minimum.
A device whose runner is below the version the hub release expects gets no new work (no session, move, child, handed operation or new device request, which `POST /v1/device-requests` refuses `409 peer_outdated`), and `GET /v1/orgs/{org}/devices` and `GET /v1/platform/fleet` serve `runner_version` per device (`{state, running, expected}`, `state` `ok` or `below_minimum_version`).
It may also carry `Agent-Device-Name: <percent-encoded UTF-8>`, the hardware name the runner proposes for its device
(a Mac: model and chip, "Mac Studio M5 Ultra"; Linux: maker and model; else the host name; 1–100 code points, one
line).
The hub keeps the newest well-formed value in `device.name_hint` (a missing or malformed header keeps it) and
returns it as the optional `name_hint` of the device rows of `GET /v1/orgs/{org}/devices`, `GET /v1/workgroups/{wg}`
and `GET /v1/monitoring/overview`.
The web shows it for a device without a label, and an admin's client writes it
once as the label (`device.profile`); a label a person set is never replaced.

Hints from hub to device (JSON frames `{"type":…}`): `hello {hub_time}`, `reconcile {}` (pull
`/v1/device/state`), `session.start {session_id}`, `session.control {session_id,action}`, `session.orchestrator
{session_id}` (KOR-57, ADR-082 §6: the task owner asked for the session as main orchestrator or stored its handover;
`GET /v1/device/sessions/{id}/orchestrator`, `11-agent-access.md` §11), `prompt {session_id,
scope_id,scope_seq,via_agent?}`, `events {scope_id,scope_seq}`, `log {org_id,seq}`, `wraps {}`, `credentials {owner_id}`,
`request {request_id}`, `ping {org_id,wg_id?,task_id?,level,entry_id}`, `decertified {}`, `browser {session_id}` (someone watches the session's browser, KOR-44: start the live frames),
`github_events {}` (platform devices only: GitHub's webhooks delivered something new, read `GET /v1/device/github-events`,
ADR-798 addendum 1), `fix_order_now {}` (ADR-1088 §6, feature `auto_fix_conflicts`: the hub made or
re-opened an order to fix a merge conflict for a session of the device: read `GET /v1/device/fix-orders`), `notice_now {}` (ADR-1316 P4: the hub ordered a notice for a session of the device: read `GET
/v1/device/notices`).
Frames from device: `heartbeat {capacity,sessions:[{session_id,state}],vms:[{vm_id,state}]}` every 15 s, and once more 250 ms after a VM state change (capacity, e.g. `pool_ready`, for the start estimate; changes in between coalesce).
Only the heartbeat of the 15 s period carries the load measurement (`cpu_use_pct`, `memory_use_pct` of the capacity, ADR-819 §2): the early one carries none and does not move the next regular one, and of a heartbeat split into several frames only the first frame carries it.
A hint carries no content; the runner always fetches the data by signed HTTP.
Frames of a placed run's stream (ADR-1776 section 4, `agent_hub.runplace.stream`; no hints): from the device `run.open`, `run.data`, `run.credit`, `run.close`, from the hub `run.paired`, `run.data`, `run.credit`, `run.closed`, each `{placement,phase,role}` with `data,more` (a fragment of at most 40 KiB of a record sealed between the two devices, base64url), `n` (credit, at most 16) or `reason`.
The hub checks an end once, when it opens, against the attempt's recorded device, state and lease, and hands every `run.data` and `run.credit` to the other end's socket, behind that socket's hints (at most 136 waiting); a fragment beyond the receiver's credit, or a grant beyond the window of 16, ends the transfer (`flow`).
One socket holds at most 4 ends; a further end gets `run.closed {reason: busy}`.
A device acts on a record only after the peer device's signature and seal opened it.
On (re)connect the runner first
reconciles, then pushes its outbox, then pulls all cursors.
Reconnect backoff: 1 s doubling to 30 s with ±20 %
jitter, reset after 30 s of stable connection (legacy `cmd_sync` rule).
Hub-side: a device is online while
heartbeats arrive (30 s); the hub never queues hints for offline devices (reconcile covers them).
The hub keeps the time
of a device's last heartbeat when its connection ends (disconnect, expiry of the online window, a hub restart, a newer
connection that replaces it): every device row that carries `last_seen_at` returns it with `online: false` while the
device is away, and `null` only for a device without an audited contact (for a device that was offline when hub
migration `0095_device_presence_kept` ran, the last contact the hub recorded in its audit is carried over: the time the
hub saw the connection end, which for an expiry lies at most the online window plus the expiry interval after the last
heartbeat; `device_presence.disconnected_at`, 02-data-model.md §2.1).

## 7. Guest control protocol (runner host ↔ guest agent)

Transport: HTTP/1.1 over the unix socket `/run/agent-guest/control.sock` in the VM, forwarded by Lima to
`<lima instance dir>/sock/agent-guest.sock` on the host (`portForwards` with `guestSocket`/`hostSocket` in the
golden template).
Only the host connects.
Header `Authorization: Bearer <control token>` (token passed by the
runner as the Lima parameter `AGENT_GUEST_CONTROL_TOKEN` of `limactl start` before the first boot and stored by
`agent-guest-harden.service` in `/etc/agent-guest/control-token`, ADR-009; compared constant-time).
JSON bodies except tar streams.

### 7.1 Endpoints

- Endpoint: `GET /v1/health`
  - Request → Response: → `{guest_version,claude_version,state:"unassigned"|"assigned"|"broken",org_id?,wg_id?,sessions:[{session_id,state}],landlock_abi,boot_id}`
- Endpoint: `POST /v1/assign`
  - Request → Response: `{vm_id,org_id,wg_id}` → `{}`; refused if already assigned to another wg (`already_assigned`)
- Endpoint: `POST /v1/sessions`
  - Request: `{session_id,task_id,parent_session_id,depth,harness:{context_markdown,personal_rules?,skills?},model:{access,model_id,env:{…}},resume_claude_session_id?,restore?:{claude_session_id,object_id,note?},initial_prompt?:{prompt_id,text,speaker?},limits:{memory_max,cpu_quota,tasks_max,runtime_max_sec,runtime_unbounded?,rest_at_limit?},profile?:{name,operations,reads}|null,fs_key?}`
    → Response: `{state:"sandbox_ready",boot_key?}`; further transitions via journal.
    `limits.runtime_unbounded` (ADR-320 section 4, change of 2026-12-19; guests with the change `ORCHESTRATOR-LIFETIME`): only `true`, only for the main session the hub marks `orchestrator_kept` (the user's hosted orchestrator); its unit gets `RuntimeMaxSec=infinity` and `runtime_max_sec` bounds only a turn of the piped second program; a request with it at depth > 0 is `request_invalid`.
    `limits.rest_at_limit` (task 01a29fc0; guests with the change `RUNTIME-LIMIT-RESTS`): only `true`, only for a main session the hub marks `rest_at_limit`; when `RuntimeMaxSec` ends the session's unit while it is `idle`, the guest ends it `suspended` instead of `failed` `agent_exited`; a request with it at depth > 0 is `request_invalid`.
    `boot_key` (ADR-538 section 3, step P3; guests with the change `ADR-538-P3-boot-key`): the public X25519 key of the guest's boot key, 32 bytes as 43 base64url characters - the key pair the guest's control process draws in its memory at each of its starts, so the same in every answer of that process and another one after its restart (`04-crypto.md` §4.15b);
    the runner keeps it with the session (`runner.session.boot_key`) and opens nothing with it; a guest of an older golden names none and its session keeps the former path (ADR-538 section 4), and an answer whose `boot_key` is no such key is not the documented answer and fails the start like every such answer (`sandbox_failed`, details `guest_error` `guest_protocol`).
    `fs_key` (ADR-776 section 4; guests with the change `GUEST-FSCRYPT`): the session folder's fscrypt key, 64 bytes as 86 base64url characters, derived by the runner from the task key and sent with every start and resume; the guest encrypts the new session directory with it and adds it to the file system again on a resume (a refusal of the kernel is `sandbox_failed`).
    `profile` (KOR-51, ADR-094 §3; guest 0.4.0 and later): the session's effective rights profile - the guest does not offer the work VM and browser tools whose type it does not allow and records an operation of another type as locally rejected (`rights_denied`).
    `harness.personal_rules` (ADR-344; guest 0.17.0 and later): the task owner's personal rules verbatim, rendered as the last block of the harness file; an older guest gets them quoted at the end of `context_markdown` instead.
    `harness.skills` (ADR-433 §4; guests with the change `ADR-433-skills`): the organization's skill set of this start, `[{name, files: [{path, content_b64u}]}]`, installed root-owned and read-only at `$CLAUDE_CONFIG_DIR/skills/<name>/` (files and directories;
    `.claude` itself belongs to the session user, so the model reads the skills from the harness block, not the directory), replacing any earlier set; absent: no skills directory.
    `question_attempt` and `accepted_turns` (ADR-2194, guests with the change `WORK-THROUGH-HANDOVER`, a main session only): the runner's attempt of this start, named back in the `sandbox_ready` record the guest accepts it with, and the count of the session's accepted prompts, from which the guest counts on for the `turn` of a continuation (`POST /v1/sessions/{id}/prompts`).
    Without `accepted_turns` the guest keeps the count an earlier start of the same session gave it, so a resumed session counts on; a session that never got one takes no registration with `turn`.
    `restore` (ADR-072 §7, not with `resume_claude_session_id`) creates the sandbox from the context staged for this session ID and resumes its conversation (`note`: the sentence about what changed, delivered as the session notice of 05-runner.md §8); without a matching staging `409 state_conflict`
- Endpoint: `PUT /v1/sessions/{id}/credential`
  - Request → Response: `{upstream_base_url,auth_header,auth_value,extra_headers:{…},provider_allowlist?:[…],wire?}` → `{}`; memory only, replaced on refresh; a model request that finds no credential is held until the next provisioning (`05-runner.md` §10.2).
    `wire` (`openai-responses`) names the program wire of the second agent program's direct form, which only that program's route forwards (`05-runner.md` §10.2b)
- Endpoint: `POST /v1/sessions/{id}/prompts`
  - Request → Response: `{prompt_id,text,speaker?,first?,turn?,again?}` → `{state:"registered"}`; `speaker`: the sender line (ADR-083 §1), returned with the acceptance as hook context; delivery result via journal (`session.state` with `prompt_accepted`/`prompt_refused`).
    `first` true (ADR-1088 §6, guest change `ADR-1088-first`): queued behind the prompt in delivery and ahead of the other waiting ones; an older guest answers `400 request_invalid`
    `turn` (ADR-2194, guest change `WORK-THROUGH-HANDOVER`): the number of the turn the continuation answers.
    The guest registers it only while its count of the session's accepted prompts equals it, else `409 state_conflict`; the count starts at the start's `accepted_turns`.
    It withdraws the prompt when another prompt was accepted before it, journaled `prompt_refused` with the reason `unregistered` and the prompt's own `prompt_id`.
    `again` true (the same change, only with `turn`, else `400 request_invalid`): the runner's registration again of that continuation, which creates nothing and queues the delivery again only while the unused row of exactly that `prompt_id` still holds that turn at the count, else `409 state_conflict`.
- Endpoint: `POST /v1/sessions/{id}/control`
  - Request → Response: `{action:"interrupt"|"stop"|"suspend"|"end_turn"|"purge",task_id?}` → `{}`; `end_turn` (CHECKPOINT-CAUSE): a `working` session whose Stop hook never came ends its turn (journal `idle`, no key into the pane) only when it waits for input - its conversation ends with a final answer and was quiet for a minute, the pane shows an input box and no running turn -,
    else `409 state_conflict`; an older guest answers `400 request_invalid` (the runner asks only a guest that has it).
    `purge` (ADR-776): the runner wipes the session's closed task; an ended (`stopped`/`failed`) session's directories, harness file, meta file and user are removed at once, then its rows in the journal database and its task's draft pull-request state (the task `task_id` names - allowed only with `purge` -, else the one of the session's meta file), else `409 state_conflict`;
    `404 not_found` once purged; `503 unavailable` with `detail.cause` `journal_unacked` while a journal record of the session is not acknowledged (nothing removed), `user_left` when its user could not be removed, or `key_left` while the kernel keeps the folder key of its directory or staging (ADR-776 section 4) (the runner asks again and its wipe waits);
    an older guest answers `400 request_invalid` (the runner asks only a guest of the change `ADR-776`)
- Endpoint: `POST /v1/sessions/{id}/files/import`
  - Request → Response: `?dir=<relative dir>&replace=true|false`, body `application/x-tar` (regular files and directories only; no links, devices, absolute or `..` paths; ≤ 512 MiB) → `{files,bytes}`; files `0600`, a member with the owner execute bit `0700` (git's `100755`, HOT-62);
    `&changes=true` (with `replace=true`, guest change `HOT-52-import-changes`, HOT-52 stage 4): the archive holds only changes - first member `.agent-import-changes.json` `{expect: {path: blob|null}, delete: [path]}`, then the written files;
    a file that is not as expected is `409 state_conflict` and nothing changes (a change of the session during the moves that follow is `409 state_conflict` too, with the earlier moves done: the runner then imports the whole tree); files it does not name are never opened
- Endpoint: `POST /v1/sessions/{id}/files/export`
  - Request → Response: `{dir,paths?:[…],known?:[…],head?,exclude?}` → `application/x-tar` + header `X-Manifest-Sha256`; `exclude` (`CHECKPOINT-EXCLUDE`, ADR-072 addendum 2026-12-12): the hub's rule for an export into the hub's storage (no runner orders one since the ADR-631, addendum of 2026-12-12: a `test.run` is never handed over),
    whose entries - and the files the listed screenshot tools wrote - are neither sent nor listed;
    regular files only, symlinks are reported in the manifest as skipped; each manifest file names its `mode` (`100755` when its owner execute bit is set, else `100644`; HOT-62); `head` (ADR-390): only the first `head` bytes of each file, the manifest's size and sha256 of the bytes sent
- Endpoint: `PUT /v1/sessions/{id}/handover/{operation_id}` **(ADR-538 §4b, guest change `ADR-538-P4-transfer`)**
  - Request → Response: `{executor,seq,kem,type}` → `{}`: the central executor the hub named for a handed-over operation (§4.16a `central-checks/route`), with its certification `seq` and X25519 device key `kem` (b64u, 32 bytes) as the runner checked them against its verified platform log, and the operation's type; kept in the memory of the control process, a newer one replaces it.
    The guest cannot check whose key it is (04-crypto.md §4.15g, "Recipient"); unknown or inactive session `404 not_found`.
    A key nothing can be sealed to (a small-order point such as 32 zero bytes, which passes `b64u_32`), found by a trial seal, is `400 request_invalid` (`/kem`) and is never stored: an executor named before stays.
    The four routes below answer `409 state_conflict` for an operation without its executor.
- Endpoint: `POST /v1/sessions/{id}/handover/{operation_id}/export` **(ADR-538 §4b)**
  - Request → Response: `{kind,dir,paths?,object_format?}` → `application/octet-stream` with the headers `X-Export-Files` and `X-Export-Bytes` (the exported files and their bytes, for the runner's checks that need no credential): the one export of the operation, sealed to its executor in the chunked form of 04-crypto.md §4.15f, each part as its length (4 bytes, big-endian) and its bytes.
    `kind` `commit_snapshot` (only for `github.commit`) is the archive `files/export` answers; `workspace_listing` (only for `github.merge_base`, with `object_format` `sha1` or `sha256`, which only it names) is one line `path NUL blob NUL mode LF` per file of that archive, sorted, with the file's git blob; another combination `400 request_invalid`.
    The envelope of the transfer stays in the control process for the operation's `params` item, which carries it; the errors of `files/export` pass on, above 512 MiB `413 size_exceeded`.
    A transfer carries at least one byte (04-crypto.md §4.15f): a `workspace_listing` of no file is `400 request_invalid` (`/dir`).
- Endpoint: `POST /v1/sessions/{id}/handover/{operation_id}/params` **(ADR-538 §4b)**
  - Request → Response: `{params}` → `{item}`: the `params` item of 04-crypto.md §4.15g sealed to the operation's executor, its body `{params}` and, after an export, `transfer` with the envelope of that export; above the relay's bound of 256 KiB of encoded content `413 size_exceeded`; params body JSON cannot encode (a number out of range, a lone surrogate) `400 request_invalid` (`/params`).
- Endpoint: `POST /v1/sessions/{id}/handover/{operation_id}/result` **(ADR-538 §4b)**
  - Request → Response: `{sealed}` (the result the executor sealed to the boot key, its signature verified by the runner) → `{state}`: `opened` with `{type,result}`, or `stale` with this start's `boot_key` when the seal was made for an earlier one (the runner asks for a re-delivery, §4.16a).
    `archive` with `{type,result}` when the result names an archive of the operation (`github.checkout`, `github.bundle`, `github.merge_base`), and `large` with `{type}` for a result above the relay's bound: both then wait for `.../transfer`.
    A seal that opens but is no result of the operation's type `400 request_invalid` (`/sealed`).
- Endpoint: `POST /v1/sessions/{id}/handover/{operation_id}/transfer` **(ADR-538 §4b)**
  - Request → Response: `?dir=&replace=&changes=` (as `files/import` takes them; ignored for a large result), header `X-Transfer-Key` (the key item sealed to the boot key, b64u), body `application/octet-stream` → `{state}`.
    The body holds the parts of the transfer the opened result named, framed as above and exactly as long as its descriptor gives.
    `state` is `imported` with `{files,bytes}` (the archive, imported as `files/import` imports it), `opened` with `{type,result}` (the large result), or `stale` with `boot_key`.
    Nothing is taken before every part opened in order and the whole matches `bytes` and `sha256` (04-crypto.md §4.15f); otherwise `400 request_invalid` (`/body`, `/key`) and the transfer stays for another try; no transfer named `409 state_conflict`; the errors of `files/import` pass on.
- Endpoint: `POST /v1/sessions/{id}/context/export`
  - Request → Response: `{workspace_max_bytes,transcript_max_bytes,trees?,exclude?}` → `application/x-tar`: context archive v1 (ADR-072 §2 and addendum 2026-12-12: `context.json`, `transcript/…`, never the workspace - the hub stores no copies of code;
    `exclude` (`guest/objects.json#/$defs/context_exclude`, the hub's `contexts.exclude`, ADR-072 addendum 2026-12-12 "a checkpoint holds no picture"): every picture of a conversation line becomes its `image_placeholder` (its other fields name what an export of workspace files into the hub's storage leaves out; no runner orders one since the ADR-631 addendum of 2026-12-12);
    a guest with the change `CHECKPOINT-EXCLUDE` answers an order without it `400 request_invalid` with `detail.cause` `decision_missing`;
    `trees` `[{dir,files,format?}]`, the blobs of each repository directory's newest commit, change `CONTEXT-NO-WORKSPACE`: `context.json` names `workspace: "none"` and `unsaved {changed,deleted,outside,unread,paths}`, paths and counts of what git does not hold (`unread`: entries the walk could not read);
    without it `workspace: "omitted_too_large"` with zero counts and no `unsaved`, not counted - never `empty`, a complete state for an older runner; `workspace_max_bytes` is no longer used); any state with directories;
    optional header `X-Folder-Key` (ADR-776 section 4, `GUEST-FSCRYPT`): the session folder's key, added before the guest reads (a malformed one `400 request_invalid`, a refusal of the kernel `503 unavailable` with `detail.cause` `folder_key`);
    transcript over its limit `413 size_exceeded`, no conversation or no complete turn yet (no `user` and `assistant` record, after a bounded wait for a quiet transcript) `409 state_conflict`; any other failure `503 unavailable` with `detail.cause` (`file_changed`, `owner_unknown`, `out_of_memory` or the error number of a failed file operation such as `enospc`; CHECKPOINT-CAUSE)
- Endpoint: `POST /v1/contexts/{id}/stage`
  - Request → Response: body `application/x-tar` (a context archive, ≤ 16 GiB; every transcript `.jsonl` line complete JSON) → `{files,bytes}`; root-only staging for the session `{id}` that `POST /v1/sessions` with `restore` creates;
    optional header `X-Folder-Key` (ADR-776 section 4, `GUEST-FSCRYPT`): the staging is encrypted with the session folder's key (a malformed one `400 request_invalid`, a refusal of the kernel `503 unavailable`); an existing session that is not `suspended` `409 state_conflict`
- Endpoint: `POST /v1/sessions/{id}/pings`
  - Request → Response: `{ping_id,kind:"whiteboard.entry"|"subagent.finished"|"operation.finished",level?,ref}` → `{}`
- Endpoint: `POST /v1/sessions/{id}/monitor/check` **(ADR-940 P2)**
  - Request → Response: `{path}` → `{script, size}`: the file of a monitor's check in the session's workspace (a regular file reached without a link, b64u, at most 256 KiB; `path_invalid`, `not_found`, `size_exceeded`) for `monitor.set_check`
- Endpoint: `POST /v1/sessions/{id}/monitor/run` **(ADR-940 P2)**
  - Request → Response: `{run_id, task_id, interpreter, script, salt, last_ok_at, state, timeout_s}` → `{outcome, error_code, started_at, ended_at, hits, state, note, operations}`: one run of a monitor's check in a transient unit as a dynamic user of its own per run (`DynamicUser`, `ProtectProc=invisible`;
    no network, no workspace, its own run directory read-only and no other run's, its private `/tmp`, the session's cgroup bounds, `RuntimeMaxSec` the time limit) with its door `AGENT_MONITOR_SOCKET` to the session's `dfx.debug` and `loki.query` (any other type `rights_denied`);
    the output checked against `contracts/monitor/run.json` (`exit_nonzero`, `output_invalid`, `bounds`, `start_failed`, `timeout`); for `ok` each hit with its `digest` and `fingerprint` under the salt (04-crypto.md §4.11d)
- Endpoint: `GET /v1/journal`
  - Request → Response: `?after=<seq>&limit=<n>&wait=<s ≤ 25>` → `{records:[{seq,ts,session_id,kind,body}],head}` (long poll); the `body` of a record of a kind with content (all but states, errors, usage, `session.tools_ready`, `session.pr_missing`, `ping.delivered`, `metrics`) of a session that got `fs_key` is `{sealed}` under the session's journal key (`agent_guest.journalseal`,
    ADR-776 section 4), opened only by the runner (`agent_runner.sessions.sealed`)
- Endpoint: `POST /v1/journal/ack`
  - Request → Response: `{through}` → `{}`
- Endpoint: `POST /v1/pending/{id}/answer`
  - Request → Response: `{status:"ok"|"error",result?,error?}` → `{}` (answers `operation.request` and `platform.query` records)
- Endpoint: `POST /v1/sessions/{id}/orchestrator/keys`
  - Request → Response: `{hub_url,hub_key:{id,public_key},platform_root_key}` → `{pairing_id,pub:{kem,sig},pop,fp}`: the agent tool of the main orchestrator draws its keys under the guest account `agent-orch` (ADR-082 §6.2, §9.7; `05-runner.md` §17.3)
- Endpoint: `POST /v1/sessions/{id}/orchestrator/handover`
  - Request → Response: `{pairing_id,ct,user_id,user_pub:{kem,sig}}` → `{}`: the handover the runner checked under the task owner's key, unopened; the tool claims in the background (`05-runner.md` §17.1 step 5)
- Endpoint: `POST /v1/sessions/{id}/orchestrator/end`
  - Request → Response: `{pairing_id}` → `{}`: the hub revoked this pairing while the session goes on, or the session ended; the guest stops the tool and deletes its keys (`05-runner.md` §17.3)
- Endpoint: `POST /v1/sessions/{id}/orchestrator/export`
  - Request → Response: `{}` → `{pairing_id, files}`: the claimed orchestrator's state directory, for its move to another VM (ADR-320 §4, `05-runner.md` §17.7)
- Endpoint: `POST /v1/sessions/{id}/orchestrator/import`
  - Request → Response: `{pairing_id, files}` → `{}`: the exported state into this VM for the running main session (ADR-320 §4)
- Endpoint: `POST /v1/sessions/{id}/orchestrator/telegram` **(ADR-706)**
  - Request → Response: `{text, prompt_id}` → `{event_id, scope_seq, session_id}`: a text from a linked Telegram account, handed to the agent tool of the claimed, running orchestrator session (`agent-platform telegram-prompt --session` as `agent-orch`, stdin `{session_id, task_id, text, prompt_id}` with the task as the guest recorded it),
    which sends it as a `prompt` of its own task with `channel: "telegram"` and the event ID `prompt_id` (a UUIDv7 the runner derives from the bot and the update); only for that session (another session `not_found`; not claimed, not running or its task unknown `state_conflict`).
    A refusal of the tool keeps its code in `detail.cause`: `not_orchestrator` and `orchestrator_starting` (the orchestrator is starting or waiting: the runner keeps the text) → `409 state_conflict`, `invalid_argument` → `400 request_invalid` (no prompt was sent), `prompt_taken` → `409 id_conflict` (the hub holds a prompt with that ID:
    the update was handed over before, by this device after a lost answer or by another device that served the bot), anything else → `503 unavailable` (outcome unknown) (`05-runner.md` §17.8)
- Endpoint: `POST /v1/sessions/{id}/orchestrator/telegram/voice` **(ADR-835)**
  - Request → Response: `{audio, prompt_id}` → `{event_id, scope_seq, session_id}`: a voice message from a linked Telegram account (`audio` its OGG/Opus bytes as b64u, at most 20 MiB; body at most 28 MiB).
    The guest checks the session as for `.../telegram`, transcribes the audio offline (`agent_guest.transcribe`: whisper.cpp with the model `small` in a sandboxed transient unit of its own - a dynamic user, no network -, at most 10 minutes of audio and 420 s) and hands the fixed first line and the transcript to the tool exactly as a text of `.../telegram`, with the same answers and refusals;
    audio that is no canonical base64url → `400 request_invalid` (`/audio`; the schema checks only the alphabet, the route the length and the unused bits of the last character before it decodes);
    no transcript from this audio (also when the unit ran its 420 s, which is final) → `400 request_invalid` with `detail.cause` `untranscribable`, audio longer than 10 minutes → `voice_too_long` (nothing was sent);
    the transcription's call failed (its unit could not be run, did not start, a child of it was killed - the out-of-memory killer, also one of the whole VM -, the image is broken - a child could not be run or the engine could not load its model -, or it ended with any other status,
    or the guest's own wait of 450 s - counted from before its stop of the units a former transcription left - ran out because `systemd-run` or the bus hung or the unit started late; a unit that already runs then is stopped by its name, one that starts only after that stop before the next transcription and at the control process's start;
    residual risk, stated: a unit whose start the bus delivers later still, after the next transcription's stop of the leftovers, runs beside that transcription until its 420 s end it) → `503 unavailable` with `detail.cause` `transcriber_unavailable` (nothing sent, nothing kept; the runner holds the update and hands it over again);
    a hand-over of the same `prompt_id` that still runs → `409 state_conflict` with `detail.cause` `voice_in_progress`, and a voice message that needs a transcription while another one runs (one at a time) → `409 state_conflict` with `detail.cause` `transcriber_busy` (nothing transcribed in either case; the runner keeps the update).
    Audio and transcript are never logged or journaled (`05-runner.md` §17.8)
- Endpoint: `POST /v1/sessions/{id}/orchestrator/telegram/file` **(ADR-908)**
  - Request → Response: `{data, name, type, caption, album, prompt_id}` → `{event_id, scope_seq, session_id}`: a photo, a document or an audio file from a linked Telegram account (`data` its bytes as b64u, at most 20 MiB; `name` and `type` the labels the attachment takes, `caption` the person's text, `album` the `media_group_id` or null; body at most 28 MiB).
    The guest checks the session as for `.../telegram` and runs the same tool with the file on stdin (`{session_id, task_id, text: "", prompt_id, file: {data, name, type, caption, album}}`, bound 600 s), which makes the prompt's text (a fixed first line and the caption), seals the file as a prompt attachment of the task's workgroup (ADR-109), uploads and commits it and sends the prompt naming it;
    answers and refusals as for `.../telegram`, the tool's `invalid_argument` (also a final refusal of the hub, `file_refused`) → `400 request_invalid` (nothing was sent); data that is no canonical base64url → `400 request_invalid` (`/data`).
    The file and the caption are never logged or journaled
- Endpoint: `POST /v1/relay/{id}/answer`
  - Request → Response: `{status,headers,body}` or `{error:"refused"|"hub_unreachable"|"too_large"}` → `{}` (answers a `hub.relay` record, `05-runner.md` §17.2)
- Endpoint: `GET /v1/metrics`
  - Request → Response:
    →
    `{vm:{cpu_usage_usec,mem_used_bytes,mem_total_bytes,disk_used_bytes,disk_total_bytes,net_rx_bytes,net_tx_bytes,uptime_seconds,load1,mem_free_bytes?,swap_total_bytes?,mem_psi_some_avg10?,mem_psi_some_avg60?,mem_psi_full_avg10?,mem_psi_full_avg60?,oom_kills?},sessions:[{session_id,cpu_usage_usec,mem_current_bytes,mem_max_bytes,tasks_current,io_read_bytes,io_write_bytes,workspace_bytes,state}],services?:{control?,api?:{rss_bytes,threads}}}`;
    the `?` fields of the memory inside the VM only when the guest's kernel has their source (`08-monitoring.md` §1.1); `services` (HOT-55) the memory and threads of the guest's two services, a unit without a cgroup left out
- Endpoint: `POST /v1/profile`
  - Request → Response: `{process:"control"|"server", mode:"record"|"dump", seconds?, rate?, threads?, gil?, idle?, native?, subprocesses?}` → `{process,mode,pid,format,bytes,sha256,data}`: a py-spy profile of the control or API process for a platform operator (`05-runner.md` §5.6; never local variables; `409 state_conflict` while one of that process runs)

### 7.2 Journal record bodies (`kind` → `body`)

- Kind: `session.state`
  - Body: `{state,reason?,claude_session_id?,at}` incl. `prompt_accepted {prompt_id}`, `prompt_refused {prompt_id,reason}`, `sandbox_ready {question_rule?}` of a main session (the question rule of the start it accepts, null for none; #2310, guest change `WORK-THROUGH-ACCEPTED`) and `question_attempt` (the runner's attempt of that start; #2335, guest change `WORK-THROUGH-HANDOVER`)
- Kind: `session.output`
  - Body: `{message_id,role:"assistant",text,turn,stop_reason?}` (from the transcript)
- Kind: `session.tool`
  - Body: `{tool_use_id,name,input_summary,input,result_summary,result_lines?,is_error,duration_ms}`: metadata only, never the content of a file, a command's output or the free input of an unknown tool (owner decision of 2026-12-12, ADR-025 addendum; `agent_guest/contentfree.py`).
    `input` is the JSON text of the input's facts by an allow-list per tool (paths, patterns, flags, numbers; of a shell command - `Bash`, `mcp__platform__workvm_exec` - only its program name: the first whitespace-separated word, at most 64 characters, and only when it is a plain word of `[A-Za-z0-9._/+-]`, else nothing;
    line counts such as `content_lines`, `old_lines`, `new_lines`, `command_lines` in place of contents; `{}` for a tool not on the list); `input_summary` its first path, pattern, URL, query, type, description or command; `result_summary` empty for a successful call;
    for a failed call the first line of the error (≤ 200 characters) of a built-in file tool, only `Exit code <n>` of `Bash` or the fixed code `refused` for a refusal of Claude Code itself (no command ran; its text may quote a hook's message), only the error code of a platform tool (its message may quote a job's output or a page), nothing for every other tool;
    `interrupted` for a call without result; `result_lines` the line count of the whole result (a successful `Write`/`Edit`: the lines of the patch of its structured response, the same from hook and transcript; missing in a record of an older guest, also after its reduction);
    `refused_by_kernel` (only `true`, else absent) for a failed call of a tool other than `mcp__*` whose whole result names `EACCES`/`EPERM` or their texts, taken before the text is dropped and counted as `sandbox_denials` (KOR-60); every kept text valid UTF-8 (a lone surrogate becomes `?`)
- Kind: `session.hook`
  - Body: `{event,tool?,decision:"allow"|"deny"|"block"|"none",reason?,path?}`; or the summary of routine calls `{event:"summary",decision:"allow",counts:{PreToolUse?,PostToolUse?},tools:{<tool>:n},from,to}` (`PreToolUse` allow and `PostToolUse` none counted per session, written at most every 10 s and before any other hook or state record; KOR-35, 05-runner.md §5.2)
- Kind: `session.file`
  - Body: `{path,op:"write"|"edit"|"delete",sha256,size}` (no patch, no content: owner decision of 2026-12-12, ADR-025 addendum); or a summary of many files `{path,op:"summary",files,deleted,bytes,paths,reason:"bulk"|"limit"}` (`paths` ≤ 20; HOT-06, 05-runner.md §6.4).
    The guest's journal reduces every `session.tool` and `session.file` record to this form before it writes it, and the runner again before it seals it (an older guest image's record with content loses it there)
- Kind: `session.terminal`
  - Body: `{offset_ms_start,frames:[[t_ms,"o",data]],cols,rows}` (asciicast v2 output events, ≤ 16 KiB data per event, body JSON ≤ 60 KiB per record; written after 100 ms of quiet, under sustained output at the latest after 1 s; 05-runner.md §7)
- Kind: `session.tools_ready`
  - Body: `{tools,at}`: the session's agent listed the platform tools (`tools/list` on `/mcp`) for the first time in this run of the agent; the first prompt is delivered only after it (HOT-09, 05-runner.md §6.1 step 6); the runner measures the start step `tools_ready`
- Kind: `session.pr_missing`
  - Body: `{since,at}`: the session's task made its first change of a repository (a file below `repos/<owner>/<name>/`, an accepted `github.commit` with a change; the empty initial commit is none) for which the guest knows no pull request of the task; `since` = `at` = that change; at most one per task and repository on a VM (contracts/changes/DRAFT-PR.md, `agent_guest.draftpr`);
    the runner sends the outbox audit `session.pr_missing {since}` and the hub names `task_row.no_pr_at`
- Kind: `usage`
  - Body: `{request_id,model,provider?,input_tokens,output_tokens,cache_read_tokens,cache_write_tokens,thinking_tokens,cost_usd?,context_window_tokens,request_bytes,response_bytes,status}`
- Kind: `operation.request`
  - Body: `{pending_id,operation_id,type,params,idempotency_key?,requested_at}`
- Kind: `platform.query`
  - Body: `{pending_id,tool,arguments}`
- Kind: `hub.relay`
  - Body: `{pending_id,method,target,headers,body}`: a signed hub request of the orchestrator's agent tool (`body` b64u), forwarded unchanged by the runner to its hub (`05-runner.md` §17.2)
- Kind: `ping.delivered`
  - Body: `{ping_id,via:"hook"|"tool"}`
- Kind: `platform.read`
  - Body: `{tool:"get_notifications",result_count}` (a read the guest answers itself; the runner records event and audit as for a forwarded read, KOR-07)
- Kind: `platform.refused`
  - Body: `{code,tool,method?}`: an MCP request refused before it was forwarded or answered; `code` ∈ `parse_error`, `invalid_request`, `method_not_found`, `unknown_tool`, `size_exceeded` (`tool` null), `params_invalid` (a tool name or null), `not_found` (`get_subagent_result`), `rate_limited` (a read tool); never arguments (KOR-07);
    `method` only with `method_not_found`: the refused method by name when it is a request method of the protocol (`server/discover`, `resources/read`, `prompts/get`, `completion/complete`, …), else `other` (HOT-09)
- Kind: `guest.error`
  - Body: `{code}`

## 8. Session platform API (MCP)

Endpoint `http://127.0.0.1:7700/mcp` inside the VM; server name `platform`; JSON-RPC 2.0 over HTTP POST with
JSON responses (no SSE).
Methods: `initialize` (echo protocol version, default `2025-06-18`; `serverInfo
{name:"agent-dfx-swiss-platform",version}`), `notifications/initialized` (202), `tools/list`, `tools/call`,
`ping`; `resources/list`, `resources/templates/list`, `prompts/list` answer an empty list and `logging/setLevel`
`{}` (HOT-09: every method a client asks while it connects is answered); others → JSON-RPC error `-32601`, among them
the probe `server/discover` of a client of a newer protocol generation, which then connects with `initialize`.
The
first successful `tools/list` of a run of the agent marks the tools as arrived (journal `session.tools_ready`).
Authentication: `Authorization: Bearer ${PLATFORM_SESSION_TOKEN}`
(constant-time comparison against the stored hash; 401 otherwise).
Every call is journaled, except refusals beyond
the per-session limits below; every journaled read is also an audit row (`read.session.<tool>`), also a read refused
before it was forwarded or answered (`rejected`); identical reads within 300 s are counted in one `audit.repeat` row
like reads over HTTP (ADR-063 section 3).
A read whose arguments the tool refused (`params_invalid`) or that
failed inside the tool is audited but sends no `platform.read` event (its body would carry unchecked arguments);
rights refusals keep their event (KOR-03).
Reads (every tool but `request_operation`) are limited per session
by a token bucket in the guest (burst 120, 2 per second); a read over the limit is the tool error `rate_limited`.
Refusals are journaled under a second bucket of the same size per session: the first refusal of a stretch over it is
journaled, the rest of the stretch is not, so a session cannot grow its records faster than the limits.
The body
limit of 1 MiB is checked after the authentication, so an oversized request of a session is journaled too
(`size_exceeded`); an unauthenticated request is `401` and journals nothing.
Results: `content:[{type:"text",text:<JSON>}]`, `isError` true for errors
with JSON `{"error":<code>,"message":<English sentence>}`.
A picture in a successful result (an object `{format,data}`
with `format` `png` or `jpeg`, such as the `image` of the operation result of `host.browser.screenshot`) follows the text
as an image item `{type:"image",data,mimeType}` and the JSON names it `{format,image_item}` (at most 8; a further,
oversized or malformed one `{format,omitted:true}`): the conversation holds a picture only as an image block, which a
context checkpoint replaces (ADR-072 addendum 2026-12-12 "a checkpoint holds no picture",
`contracts/mcp/tools-call.result.json`).

The orchestrator session (ADR-082 §6.5, §9.7) has a second path, `POST /mcp-orchestrator`: same authentication, only for
the session that is the claimed main orchestrator (else `404`), forwarded to the MCP server of its agent tool
(`05-runner.md` §17.5).

### 8.1 Tools

All argument objects have `additionalProperties:false`.
Integers reject booleans.

- Tool: `get_context`
  - Arguments: `{}`
  - Result: `{org:{id,name},workgroup:{id,name,is_default},task:{id,title,state,owner:{id,display_name}},session:{id,parent_session_id,depth,model_id},rights:{workgroup:"read"|"write"},limits:{subagent_max_depth,subagent_max_parallel,subagent_max_total},agent:{kind,handle,name,name_source,main:{handle,name},parent},children:[{session_id,handle,state}],api_version:1}` – `agent`:
    who this session is (`main`/`subagent`, handle `#<task number>[.<agent path>]`, the main agent's name given by a person (`task.agent_name`) or automatic, `parent` null for a main session); `children`: its own child sessions, oldest first, at most 100 (KOR-52, ADR-095 §3); both only for a guest from 0.5.0 (HOT-23)
- Tool: `list_workgroups`
  - Arguments: `{}`
  - Result: `[{id,name,is_default,my_access}]` – names of all org workgroups (archived ones left out); `my_access` = the session's access: the task owner's explicit access for the own workgroup, else null (a session reads only its own workgroup, ADR-636)
- Tool: `list_members`
  - Arguments: `{scope:"org"|"workgroup",workgroup_id?}`
  - Result: `[{id,kind,display_name,role|access}]`; `workgroup_id` (only for scope `workgroup`, default own workgroup) may name only the own workgroup; another one is `forbidden` (ADR-636)
- Tool: `list_tasks`
  - Arguments: `{state?,limit?≤100,before?,workgroup_id?}`
  - Result: tasks of the own workgroup (`workgroup_id` may name only it; another one is `forbidden`, ADR-636) `[{id,title,state,owner_id,created_at,last_activity_at}]`
- Tool: `get_task`
  - Arguments: `{task_id,ci?,ci_check?,ci_before?}`
  - Result: `{id,title,state,owner_id,created_at,sessions:[{id,state,depth,parent_session_id}],operations:[{id,type,state}],ci?}` – a task of a readable workgroup (the hub's task row names it), any other is `not_found`
  - With one of the `ci` arguments the result also holds `ci`, `{events,next_before,unverified}`: the task's `ci.check` events newest first with the masked failure tail of a red check (`agent_runner.queries.ci`).
- Tool: `get_task_messages`
  - Arguments: `{task_id,after?,limit?≤200}`
  - Result: chat items `[{seq,kind:"prompt"|"output",author_id,ts,text}]` of a task of a readable workgroup
- Tool: `get_whiteboard`
  - Arguments: `{level:"org"|"workgroup"|"task",task_id?,workgroup_id?}`
  - Result: `[{entry_id,author_id,created_at,updated_at,text}]`; `task_id` exactly for level `task` (a task of a readable workgroup), `workgroup_id` only for level `workgroup`
- Tool: `get_notifications`
  - Arguments: `{}`
  - Result: content-free pending pings `[{ping_id,kind,level?,ref,at}]`; marks them delivered
- Tool: `request_operation`
  - Arguments: `{type,params,idempotency_key?:string≤128}`; instead of `params` the same object as JSON text `params_json` (a model path that sends an object of free keys empty;
    the guest parses it strictly - no duplicate keys, no `NaN`/`Infinity` - and applies the storable rule of the object form before every check, an empty `params` next to it is ignored, both with content or text that is no such JSON object are `params_invalid`)
  - Result: `{operation_id,status:"succeeded"|"failed"|"rejected"|"duplicate"|"denied"|"pending",result?,error?,duplicate_of?,waiting?}`; waits up to 20 s for a final state, else `pending`; a `pending` operation that waits for GitHub carries `waiting {reason:"github_quota"|"github_unavailable",until,message}` (HOT-52: the platform checks it again at `until` and goes on or holds it again;
    a guest with the change `HOT-52-waiting` gets it at once)
- Tool: `get_operation`
  - Arguments: `{operation_id,wait_seconds?≤30}`
  - Result: as above; waits up to `wait_seconds` (30 when absent) for a final state, else `pending`; a `pending` answer to a main session about its own operation carries `wake?` (WAKE-NOTE), the platform's sentence that the session gets a prompt when the operation is final, so with nothing else to do it ends its turn instead of asking again (`05-runner.md` §9 "Wake";
    not for an operation of another session, a duplicate whose original still runs (`duplicate_of`), an operation of the class `ask` or a guest without the change)
- Tool: `list_operations`
  - Arguments: `{limit?≤100}`
  - Result: operations of the own task (no `task_id` yet: the hub's task detail has no `created_at`, so another readable task's operations are read with `get_task`)
- Tool: `get_usage` **(KOR-53)**
  - Arguments: `{workgroup_id?,since,until?,by?:"task"|"session",before?,limit?≤200}`
  - Result: `{workgroup_id,since,until,by,total,rows,next_before}` – usage of a readable workgroup in a period (≤ 92 days): per task or per session started in it (session rows: `task_id,parent_session_id,depth,state,model_id,created_at,ended_at` – the subagent tree across tasks), requests, tokens, provider cost and charged amount (micro-USD), runtime, operations and failed operations;
    `total` on the first page only (ADR-097 §3)
- Tool: `list_audit` **(KOR-53)**
  - Arguments: `{workgroup_id?,since?,until?,action?,task_id?,session_id?,group_by?:"action",before?,limit?≤200}`
  - Result: `{rows:[{seq,at,actor_kind,actor_id,action,result,task_id,session_id,target_kind,target_id,detail}],next_before}` – the audit rows of a readable workgroup newest first (`detail` reduced to flat tokens) or `{groups:[{action,result,count}],truncated}`
- Tool: `list_workgroup_operations` **(KOR-53)**
  - Arguments: `{workgroup_id?,since?,until?,type?,state?,group_by?:"type",before?,limit?≤200}`
  - Result: `{operations:[{operation_id,task_id,session_id,type,state,error_code,created_at,finished_at}],next_before}` – the operations of every task of a readable workgroup, or `{groups:[{type,state,error_code,count}],truncated}`
- Tool: `get_metrics` **(KOR-53)**
  - Arguments: `{workgroup_id?,entity_kind:"session"|"vm"|"workvm",entity_id,metric,since,until?,step}`
  - Result: `{entity_kind,entity_id,metric,points:[[ts,value]]}` – a monitoring series of an entity of a readable workgroup (≤ 1000 points)
- Tool: `get_subagent_result`
  - Arguments: `{session_id,wait_seconds?≤30}`
  - Result: `{session_id,state,final_text?,finished_at?,instruction_id?,reason?,cause?}` – only for child sessions of the calling session; answers the child's newest instruction (ADR-088 §1): `working` (or a start state) with `instruction_id` while it waits or its turn runs; `idle`/`suspended` with `final_text`, `finished_at` (end of that turn) and `instruction_id` once that turn ended;
    `stopped` with `final_text` of the last turn, `finished_at` and `instruction_id`; `failed` with `finished_at`.
    `final_text` = last assistant message of the turn (≤ 64 KiB); empty when read an hour or more after the turn ended (watch window and outbox retention, `05-runner.md` §2.3); for a child on another device (ADR-631 §7) readable while the child lives and empty from an hour after it ended (`05-runner.md` §13).
    `wait_seconds` (30 when absent) waits for the end of the newest instruction's turn or of the child; an answer while that turn waits or runs carries `wake?` for a main session (WAKE-NOTE): it gets a prompt when the turn ends, so with nothing else to do it ends its turn instead of asking again (`05-runner.md` §9 "Wake").
    A child on a guest before ADR-088 answers the former shapes (no `instruction_id`, `final_text` only once `stopped`)
    A failed child and a child that waits because a device refused it for capacity carry `reason?` (`{code, detail?}`) and `cause?` (one sentence) for a guest with SUBAGENT-RETRY; with the first child's ID the tool answers the hub's newest attempt of a refused child (`05-runner.md` §13)
    The `cause` of a waiting child with the hub's attempt listed says that the platform tries it again on another device; of one the hub has not decided about yet, only that the hub has not decided yet whether another device takes it

The work VM tools (`workvm_*`, `13-work-vm.md` §3) and the platform browser tools (`browser_navigate`,
`browser_snapshot`, `browser_click`, `browser_hover`, `browser_type`, `browser_select`, `browser_press`,
`browser_scroll`, `browser_wait`, `browser_evaluate`, `browser_upload`, `browser_dialog`, `browser_tabs`,
`browser_download`, `browser_screenshot`; KOR-44, `13-work-vm.md` §13.4) are forwarded
as `workvm.call` and are not reads (no `platform.read`, no read audit).

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), last steps of
> P7): the central executor, which holds the workgroup keys, evaluates and answers the read tools of a session on a
> platform device and seals the answer under the session key; the runner carries the request and the answer.
> The
> read scope of the paragraph below does not change with it, including the condition that the session's device is
> assigned to W and the answer `unavailable` otherwise; only who evaluates it changes
> (`agent_runner.queries.rights` today).

Read scope (ADR-089 as amended by ADR-636, KONZEPT E-72 point 2C): a session reads its own org (workgroup names,
members of either `list_members` scope, org whiteboard; while the own workgroup is released to support, ADR-096, no
turn reads them, whoever started it, because support persons write in its tasks: `forbidden` "This workgroup is
released to support, so its sessions read only this workgroup, not the organization level (workgroup names, members,
the organization's whiteboard), until the release ends."; `get_context` then shows the org, the workgroup and the task
owner by their IDs instead of their names; the context block of the session's start keeps them as of that start,
`support.info` names them as of the release or its last update, ADR-089 §1, ADR-096 §4) and its own workgroup (tasks,
messages, whiteboards, operations; the owner's explicit access), evaluated on the verified membership log at call time (`agent_runner.queries.rights`) - whoever instructs
it.
Another workgroup is `forbidden` "A session reads only its own workgroup and the organization level (workgroup
names, members, the organization's whiteboard); another workgroup's content is read by a task in that workgroup."
for every W alike, also for a process analysis (profile `analysis`, ADR-097).
The person of the read's turn (the turn's
acting user; for a child the acting user of the instruction it accepted last) is captured when the `platform.query`
record is journaled, for the audit only.
Content is taken
only from events sealed in the checked workgroup's scope, so a hub naming a wrong workgroup for a task cannot widen a
read.
`get_operation` and `list_operations` stay with the own task; credentials stay out of reach.
Writes stay in
the own workgroup and task; a task owner who lost write access turns `request_operation` into `denied`.
The audit
detail of every `read.session.<tool>` has `read_wg_id` (the workgroup read, null on the organization level) and
`triggered_by` (the person of the turn, null when unknown).

The four analysis reads (`get_usage`, `list_audit`, `list_workgroup_operations`, `get_metrics`; KOR-53, ADR-097 §3)
read one workgroup each (`workgroup_id`, default the own) under this read scope, through the device routes of §6.1;
the organization level (audit rows without a workgroup, the organization's billing) is not read by sessions.
The
runner checks every row of the hub's answer (organization and workgroup, the contract's form) and drops the rest; an
audit row's `detail` reaches the model only as flat tokens (keys `[a-z_]{1,32}`, values integers, booleans, null or
strings of `[A-Za-z0-9_.:/+=-]` up to 64 characters).
A `target_id` outside `[A-Za-z0-9_.:/@+=-]{1,128}` is null.
The hub chooses at most 16 detail entries of a row (§6.1): `event`, `reason`, `code`, `attempt` and `state` first,
then the key the value of `reason` names when the detail has it, then the others by key order (ADR-097 §3).

### 8.2 Hooks contract (guest side; behaviour in `05-runner.md` §5)

`POST http://127.0.0.1:7700/hooks/<Event>` with the Claude Code hook JSON body.
Responses:
PreToolUse → `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"allow"|"deny","permissionDecisionReason":…}}`;
UserPromptSubmit → `{}` (accepted) or `{"decision":"block","reason":"Not taken by agent.dfx.swiss: a platform prompt is being delivered into this session, the delivery of this same text just failed, or the check could not be made. Send it again once the session is idle; the text of a failed prompt is taken again 10 minutes after its failure."}`;
PreToolUse / PostToolUse / UserPromptSubmit with pending pings (never `Stop`) → additionally
`{"hookSpecificOutput":{"hookEventName":<event>,"additionalContext":"agent.dfx.swiss notice: <n> new item(s) available (<kinds>). Use mcp__platform__get_notifications to see them."}}`;
the first of these answers after a resume or restore carries the session notice once (`additionalContext` starting
with `agent.dfx.swiss session notice: `, the sentence about what changed and the session facts the conversation does
not know; a ping notice follows after a blank line; KOR-33, 05-runner.md §§5.5, 8);
all others → `{}`.

### 8.3 Operation registration (runner → hub)

`POST /v1/device/operations`:
`{operation_id,session_id,task_id,wg_id,type,requested_at,local_check:"passed"|"rejected",error_code?,dedupe:{epoch,tag}|null,params_event,github_identity?,triggered_by?,label_ci?:{requested,present,review1},review_once?:{review,run,head,defects,blocks_merge,model?,posted:[{comment_id,defects,blocks_merge,model?}],pull},merge_release?:{base_release,head_release},dispatch_pull?:{epoch,tags,workflow?},ready_target?:{wanted,repo?,number?,head_sha?,pull?:{epoch,tag}},review_record?:{repo,number,head_sha,run,passes,models,findings},pull_page?:{repo}}`
→ `{state:"accepted"|"duplicate"|"denied"|"rejected",error_code?,duplicate_of?,original:{state,result_event_id?}?,child_session_id?,child_elsewhere?,executor_id?,dispatch_pull?:{tag}|{refused},ready_target?:{accepted}|{refused},review_record?:{accepted}|{refused},pull_page?:{prefix}}` (the ADR-631 fields and `executor_id` below).
Hub checks in this order: H1 session belongs to device and is not stopped; H2 actor (task owner) has `wg:write`
now; H3 type known and enabled; H3a the label `ci` (ADR-983): a type that can set labels (`github.create_issue`,
`github.update_issue`, `github.update_pull_request`, `web.request`) is `rejected` with `runner_outdated` when its registration names no
`label_ci` (the facts the device read at GitHub, in plaintext, sent only to a hub with `limits.api` 2: the hub never
sees the parameters, so it fails closed; a device that did not announce `code.runner_outdated` reads `params_invalid`, a code every runner knows, `agent_hub.compat`) and with `label_forbidden` when
`requested` is not `false`, `present` is not `true` and `review1` is not `true`; H3b one review comment of a kind per
head (ADR-1145): a type that can write a review comment (`github.comment`, `web.request`) is `rejected` with
`params_invalid` when its registration names no `review_once` (`{review,run,head,defects,blocks_merge,model?,posted,pull}`, read at GitHub,
sent only to a hub with `limits.api` 3; the optional `model` of a second run and of each posted review - the `model_number` every pass lane of its block names alike, else null - only to a hub with `limits.api` 7) and its device announced the feature `review.once` (a runner older than
ADR-1145 sends no facts, and its comments pass as before, ADR-1145 as amended 2026-12-15) and with `review_duplicate` when it is a review whose `run`, `head`,
`defects`, `posted` or `pull` is `null`, or a posted review of the same kind and head has the same result (`defects`,
for a second run also `blocks_merge`; a Review 2 with `blocks_merge` false clears an older blocking one) or an unknown
`defects`, or (after H5) another accepted operation that has not failed holds the same pull request, head, kind and result (`hub.review_claim`);
a second run of another model is no repetition only when both models are known and differ, an unknown model on either side stays one (ADR-1145 as amended 2026-12-19),
and a claim whose model was never recorded (`model_read` false) stops holding a second run of a known model once its operation succeeded `reviews.SETTLED` (15 minutes) ago; H3c a release (ADR-695 addendum of 2026-12-14): a `github.merge` is
`rejected` with `runner_outdated` (a device that did not announce `code.runner_outdated` reads `rights_denied`) when its registration names no `merge_release` (`{base_release,head_release}`, sent only
to a hub with `limits.api` 5) and with `merge_release_base` when either fact is not `false`;
H3d a session's merge is the hub's merge request (ADR-1905): a `github.merge` without `merge_target` (`{repo,number,head_sha}`, sent only to a hub with `limits.api` 8) is `rejected` with `runner_outdated`, an accepted one answers the hub's merge request of the task owner as `merge_request`;
H4 type-specific limits (subagents: depth, parallel, total; budget); H5 duplicate:
`dedupe_slot` (`wg_id`,`epoch`,`tag`) held by an operation in `accepted|executing|succeeded` whose slot has not
expired → `duplicate`; H6 accept: take the slot with `expires_at = now + window`.
`local_check:"rejected"` is
stored as `rejected` without H2–H6 (still audited).
Every outcome writes `operation` + transition + audit.
Mac booking (ADR-1106, only while the switch `mac_booking` is on and the device announced `mac.booking`): a `mac.request` that passed names `mac_booking:{duration_minutes?}` in plaintext; an accepted one of a workgroup whose booked box is in another device's stock, or whose booking is `pending` on the `mac.request` that created it, is `rejected` with `workvm_unavailable` (asked again).
Otherwise the accepted `mac.request` books the workgroup's Mac or takes it for the session and the answer names `mac_booking:{booking_id,ends_at,minimum_hours,holder_seq}` (`holder_seq`: the number of this hold); an accepted `mac.release` of the holder names `mac_booking:{booking_id}`; a repetition answers the same order.
H4c, the pull request and the workflow file of a workflow dispatch (ADR-1259 section 3, rule E-76): a `github.workflow_dispatch` that passed names `dispatch_pull:{epoch,tags,workflow?}`, sent only to a hub with `limits.api` 4.
It holds the workgroup's current epoch, the link tags (`crypto.pr_link_tag`, as `POST /v1/device/pr-links` registers them) of the open pull requests whose head is its branch in the repository itself, at most 20, and the fact `workflow` (whether the workflow file on the head is one the default branch held as its own state: `same`, `changed`, `new`; absent without a pull request).
No `dispatch_pull` ⇒ `rejected` with `params_invalid` (fail closed); `workflow` `changed` or `new` ⇒ `rejected` with `rights_denied`; then the hub matches the tags against its own links of the task (`hub.pr_link`, under that epoch): none matches ⇒ `rejected` with `rights_denied`; a match without `workflow` `same` ⇒ `rejected` with `params_invalid`.
A refusal with `rights_denied` answers its reason (`dispatch_pull:{refused}`: `workflow_changed`, `workflow_new`, `not_own`), also on a repetition; an accepted one answers the tag it matched (`dispatch_pull:{tag}`), also on a repetition, absent once no tag matches any more.
H3e, Ready of a pull request (WP-29b of ADR-1932, ADR-1939, `agent_hub.operations.readying`): a runner that announces
`ready.hub` names `ready_target` in every `github.update_pull_request` that passed, sent only to a hub with
`limits.api` 9 (the device state's `limits.api` is 9 since this change; 8 is ADR-1905's `merge_target`):
`{wanted:false}`, or for `draft` false on a draft `{wanted:true,repo,number,head_sha,pull:{epoch,tag},actor?:{id,login}}` (`actor`: the GitHub account the operation acts as, a fact the runner names where it knows it).
No `ready_target` ⇒ `rejected` with `params_invalid` from a device that announced `ready.hub`.
From any other device (a runner without the raise file `ADR-1939.json`, versions below 17) it is `rejected` with `runner_outdated` (a device that did not announce `code.runner_outdated` reads `params_invalid`) when its runner version is below `policy.GATE_WORK_MINIMUM` (7) or unknown.
The version is `device.runner_version`, read with the device's features in one statement.
Such a runner's own Ready rule takes the base's `review2_model`, and `draft` is sealed, so every `github.update_pull_request` of it is refused, a change of a title or a text too (ADR-1932, amendment of 2026-12-22 point 3); its VM work goes on, `MINIMUM` stays 6.
From a runner of version 7 or later the registration is decided as before: the runner keeps its own Ready rule, which takes the hub's `review2_models`, and hub and runners are released in any order.
With `wanted` true the hub decides from its own records and facts, in indexed statements of one pull request
(ADR-1191): the plaintext repository and number name a pull request the task works on by the hub's own records
(`hub.core_pull_task` by title or in a working role, as H3d reads it, under every key epoch: the tag decides nothing,
else `not_own`), the repository is coordinated (else `not_coordinated`), the pull request is open at that head and a
draft in the reader's row, and its facts of exactly that head pass the Ready rule (no person's draft hold as ADR-1905
reads it - the `actor`'s, bots' and apps' draft events hold nothing -, a decided Review 2 model, Review 1 and a clean
Review 2) and the hub's writer can write for the organization.
A refusal is `rejected` with `rights_denied` and answers `ready_target:{refused}` (also on a repetition, `replayed` when the facts would pass now); an accepted one records the hub's `ready` intent (mode `hub`, carried out by `agent_hub.prflow.ready`) and answers `ready_target:{accepted:true}`, only with a recorded intent.
The decision is one statement per registration, reused for the refusal and the answer (ADR-1191): per given tag one probe of the primary key of `hub.pr_link` with workgroup, epoch and tag in the index condition, so it does not grow with the links of the workgroup.
H3f, the review record of a `review.verdict` (docs/platform/pull-request-records.md, "How a review is recorded";
`agent_hub.operations.review_records`; only while the switch `pull_records` is on, else the field is ignored and the
registration is decided and answered as before): a runner names
`review_record:{repo,number,head_sha,run,passes,models,findings:[{class,harm?,reopens?}]}` for a `review.verdict` that
passed and whose parameters name `record`, sent only to a hub with `limits.api` 12; on any other type or a
registration that did not pass the local checks it is `400 request_invalid`.
The hub checks, before anything is written, in indexed statements of one pull request: a listed, coordinated core
repository of the task's organization (else `not_core`), the closed lists and limits of `agent_hub.records.lists`
(`review_facts`, `findings_limit` above 50, `harm_missing`, `finding`), a row of the pull request (else `not_kept`, held
to the end), exactly its kept head (else `stale_head`), a link of the session's task to it in `hub.core_pull_task`
(else `not_reviewer`) and no review record of the same run at the head (else `review_recorded`).
`not_core` and `not_kept` refuse nothing: the hub keeps no row of the pull request, so the review stays a comment; the
verdict is decided as without the field and, accepted, answers `review_record:{refused:"not_core"|"not_kept"}`, storing
nothing.
Every other reason is `rejected` with `params_invalid` and answers `review_record:{refused}` (`open_todos_limit` belongs
to the to-dos from findings, a part of its own); nothing is stored.
H3f refuses after the dedupe slot (H5/H6): the same verdict repeated under a new operation ID (the runner's tag of
repository, number, head and session) is the `duplicate` of the first, never `review_recorded`.
An accepted one with a record stores the record and its findings in the accepting transaction (the hub counts the
classes), compares it with the review comment of the same head and run the reader keeps (`hub.core_pull.record_agreed`,
`record_differed`; a comment read later is compared by the reader) and answers `review_record:{accepted:true}`.
While the switch `records_decide` is on, the record decides in the same transaction, right after it is stored
(`agent_hub.records.store.decide_review`, only in a listed coordinated repository): it writes the row of
`hub.core_review` with the record as its source and the review columns of `hub.core_pull` from the review records of
the current head with their change rows (`agent_hub.pulls.records.write_reviews`), records for a clean Review 1 the
dispatch of the head's light checks as the flow's intent (only while `hub_pr_orchestration` is on and the repository
has a release chain), and the frame `pulls` of the organization goes out after the
commit when the review columns changed; the reader then sets nothing from a parsed review comment.
Off, the record writes no row of `hub.core_review` and no review column of `hub.core_pull`, which the review comment
alone keeps writing.
The audit row of the decision keeps what H3f decided (detail `review_record`: `accepted` or the reason; absent when it
decided nothing, also when an earlier check refused with the same code), and a repetition answers exactly that, read
with the audit row the repetition reads anyway.
The verdict's result names it for the session (`review_record:{accepted:true}` or `{refused,message}`).
The runner carries out only a dispatch whose answer names one of its tags and fails it `upstream_error` (`decision_missing`) otherwise.
The page address of a pull request (pull request #2279, `agent_hub.operations.pullpage`): a `github.create_pull_request`, and a `github.update_pull_request` that changes `body`, that passed names `pull_page:{repo}` in plaintext, sent only to a hub with `limits.api` 11 (the device state's `limits.api` is 11 since this change) whose device state publishes `limits.pull_page_link` true.
With the switch off, absent or of any other value the registration is the one it was before the change.
An accepted one is answered `pull_page:{prefix}` - the hub's public address, `/github/`, the repository as the hub keeps it and `/pull/` - while the switch `pull_page_link` is on and the repository is a listed, coordinated repository of the task's organization (one probe of `hub.core_repo`), also on a repetition; otherwise, and to a registration without the fact, the answer names nothing of it.
The runner puts that address with the number first in the text it writes; no registration is refused for the fact.
The switch of the finding classes (ADR-2294): the device state names it as `limits.finding_classes`, true while the switch `finding_classes` is on, read from the hub's switches without a statement; the device's copy of the guard reads the review comments with it, and absent (an older hub) it is off.
GitHub identities (KOR-47, ADR-078 §6): `triggered_by` is the human whose instruction the operation follows and
`github_identity` the identity a `github.*` operation acts with (for `subagent.request`: the child session's
identity).
The hub stores both on the operation and in its audit and returns them with the operation rows.
With H2a
(as amended by ADR-636, KONZEPT E-72) it denies (`rights_denied`) a `github_identity` that is neither an own record of
the task owner nor - never in a private organization, ADR-113 - a company record of an organization the owner is an
active member of; `triggered_by` decides nothing: one that names no active member of the task's organization is
accepted, and the audit then names nobody.
It also denies a `github.*` registration without
`github_identity` (a runner from before KOR-47) when the task or session has a GitHub identity or a default of the
task's workgroup or organization exists, so an old runner never acts with another account than the chosen one.
`subagent.request`: the child session gets the registration's `github_identity`, else its parent's.
Rights profiles (KOR-51, ADR-094 §3): check **H2b**, right after H2a, denies (`rights_denied`) a type the session's
effective profile (§4.13) does not allow, and for `subagent.request` a `child_profile` (the profile name of the
request, plaintext) that does not resolve in the task's workgroup, allows more than the requesting session or names the
built-in `orchestrator` (only the creation of a hosted orchestrator gives it, §4.13).
An
accepted request that named a `child_profile` stores its snapshot on the child and answers the child's effective
profile as `child_profile` (`null` = every right); without one the answer has no such field and the child has its
parent's rights.
The access order (ADR-818 §5): the hub decides the model access of the child in the registration's transaction - for
`child_model` when the registration names it (the `model_id` the request asked for and the runner allowed, plaintext,
only to a hub with `subscriptions.api >= 6`; kept as `session.requested_model`, a required model), else for the model
of the task owner's setting for subagents (ADR-1032, below), else for the task's or the owner's model - and answers the order as `child_access` (the form of `sessions[].access`, §6.1; `null` while
the hub made no decision), because the child starts before the next device state lists it, and with it
`child_model:{model_id,required}`: the model the child runs, read after the order was recorded
(`agent_hub.models.access.model_of`).
For a review subagent of a preferred Review 2 model the hub cannot use it decides for the base's `review2_model`
instead (ADR-1882 amendment of 2026-12-23): `session.requested_model` and `child_model` then name that model, required,
and the runner starts the child on `child_model`, not on the request's `model_id`; the request's `model_id` counts at
the runner only for an answer whose `child_model` names no model (ADR-818 §5, amendment of 2026-12-23).
The hub decides the access for the registration's `child_model`, else the
model of the task owner's setting for subagents, else the task's (the request's and the task's required when a person
chose them, a preference when the hub chose them as an executor or role model, ADR-1012 §4; the setting's always
required; ADR-641 §2 as amended by
ADR-1032: a child that names no model runs the setting's model, else the task's), else - for a child nobody chose a
model for - the model of the binding it takes over from its parent (ADR-791 §2, ADR-818 §11: the parent's family and
model), else the owner's default.
An order with an access binds the child in the same transaction, and the answer
then names the model of the child's binding: that model with `required: true` when the catalog of the ordered kind
allows it - so the owner's default comes back with `required: true` as well, and so does the model of the parent's
binding -, else the default of the ordered kind: the platform default with `required: true` for DFX access, and
`model_id: null` with `required: false` for a subscription or an API key (the agent's own default runs there; also
for a parent's binding to its family's default).
While the order bound nothing (it names no access): the
registration's `child_model`, else the subagent setting's, else the task's, with `required: true` unless the hub chose
it as an executor or role model (ADR-1012 §4), else the owner's default with
`required: false`; `model_id` `null` when none of them names one.
The runner starts the
child on that model, as a required one where the hub says so.
Only a device whose
runner announced the feature `model.access_order` gets the field: the parser of an older runner refuses unknown fields
of this answer, and for such a runner the order is recorded as not applied.
The model of the subagents ([ADR-1032](../adr/1032-a-personal-model-for-subagents.md)): between the registration's
`child_model` and the task's model stands the model of the task owner's setting for subagents
(`settings.subagent_model_id`, §4.1) - the request's model, else the setting's, else the task's, else the owner's
default.
The hub reads the setting once, in the transaction that creates the child, and keeps it with the child
(`session.subagent_setting_model`; a later change of the setting changes no existing child).
For a child of a task handled by `orchestrator` the hub does not read the setting: its subagents keep the models of
ADR-1012 §4 (§4.1, `executor_model`).
It is a required model
like the request's and the task's (only access kinds whose catalog allows it, never another model), a child on it
takes no binding of its parent and is bound by its own first order to the family of that model, and `child_model`
then also carries `source: "subagent_setting"` (absent for every other model): a child the hub ordered no access for
fails at its start with the order's reason (`model_access_unavailable`, `model_quota_exhausted`, or
`combination_unavailable` on a task pinned to a combination whose access does not serve the model), and its runner fails
the `subagent.request` with a sentence that names the model, the setting it came from, that reason and the two ways on
(an explicit `model_id`, or another setting).
A child the hub placed on another device fails its request with the same sentence: the hub lists it to the parent's
device with `remote_children[].setting_failure` `{model_id, reason}` (§6.1).
While the requesting device has not announced `model.access_order`, a `subagent.request` whose child would take the
setting is `denied` with `model_not_allowed` and no child is created, and a
child placed on another device goes only to a device that announced it - the rule of the task's model (ADR-641,
amendment 2026-12-12): such a runner gets no `child_model` (and does not name the
model its request asked for), so it would start the child on another model.
With the setting null nothing of this
applies, and every answer is the one of before.
Central executors (ADR-538 §4, step P1, §4.16a): an accepted operation that needs a credential (`github.*`,
`mail.find`, `dfx.debug`, `web.request` of ADR-904 S1b, `mail.draft`, `mail.send`, `mail.label` of ADR-904 S2a,
`telegram.find`, `telegram.send` of ADR-904 S2b) of a session on a platform device goes to a central executor only
when its registration names the hand-over below: to the executor the operation's route names, an online valid central
executor that announced `central.operations` and serves the
session's workgroup (the route names the one with the smallest ID, §4.16a).
The row stores it (`executor_id`), the answer names it
(`executor_id`, also on a repetition) and it gets the hint `reconcile`: it executes the operation and reports the
result event and the steps (`operation_transition` in its own outbox, §6.1), and the session's device does not execute
it and may only report `expired` for it.
The operation row of the `operation` frame and of the operation reads (§5)
names it as `executor_id` (null: the session's device executes it), so a client accepts the `operation.result` event
of that author.
Without a hand-over, for a device of an organization (D-538-1) and for an
older runner the session's device executes it as before; registration, rights and dedupe do not change.
The hand-over per session (ADR-538 §4b point 1; the registration and its routing are built, `agent_hub.central.store.route_operation`, while no runner sends it yet, the next line names the runner's part, and the hub delivers `boot_key` and `boot_sig` to the executor in `central.operations` of `api` 3, §6.1).
Sent only to a hub with `limits.api` 6, a registration names `handover: true`, the session's `boot_key` and the device's signature `boot_sig` over it (04-crypto.md §4.15f) only for a session whose guest reported a boot key and runs the guest change `ADR-538-P4-transfer`, and only after the central executor's pre-check answer (§4.16a).
The three come together and only with `local_check: "passed"` (`400 request_invalid` with the pointer `/handover` otherwise).
The hub stores `boot_key` and `boot_sig` with the operation, compares both on a repetition (`409 id_conflict`) and never checks `boot_sig`: it hands both to the executor, which seals nothing to a key whose signature does not verify against the session device's key in its own verified platform log.
From `limits.api` 6 the hub routes an operation to a central executor only when its registration names `handover: true` and the registering runner announced `central.handover`; a registration without it stays with the session's device, also from a runner that announced `central.handover`.
A handed-over operation goes to the executor the operation's newest route names (§4.16a, `central-checks/route`), which answered its pre-check and kept the parameters and the archive of that request for the execution.
That holds while that route names the registering device, the session and the type and its executor is still among the executors that may take the operation under the certification of the route.
Otherwise - also from a runner that did not announce `central.handover` - the operation is `rejected` with `params_lost` (nothing ran, retryable), so the registration and the route never disagree.
A registration with `handover: true` from a device that did not announce `central.handover` is `rejected` with `params_lost` as well, never `request_invalid`: nothing ran, and the runner registers the operation again without the hand-over.
The hub's routing asks only that the route's executor still serves; whether that executor answered the pre-check it does not check, because the executor itself executes only parameters it kept from a pre-check request of that operation and refuses everything else.
The registration carries no content; the operation row keeps `boot_key` and `boot_sig` (hub migration `20261216063512_operation_handover`) for the executor's result.
The facts of H2a, H3a, H3b, H3c and H4c of a handed-over operation come from the central executor's pre-check answer (§4.16a, `POST /v1/device/central-checks`) instead of the device's own reads at GitHub; the checks and their order do not change.
A handed-over operation's whole result reaches the session sealed to its boot key (04-crypto.md §4.15f) through the transfer relay, signed by the executor; the result event keeps the stored form (§10), and the session's git metadata comes back sealed to the device's key (kind `gitstate`), never in the stored form.
Above 256 KiB and for an archive only the seal and the key item go through the relay, and the parts travel over the archive channel between the session's runner and the central executor (§4.16a).
A task that moves (ADR-631; no gate since ADR-1284): while a release mark of the task's
main session is open, or the session is `stopping` with `device_short` and no person asked to stop it
(`session.control` `stop`; after a person's stop operations are accepted, §4.6.3), every registration of the task's
sessions fails with `503 unavailable`, `detail.reason` `device_short` and `Retry-After` - nothing is stored (no
`rejected` operation, the params event rolls back), the runner keeps the row and sends it again, and the bound of a
cut (§4.6.5) never counts it.
`subagent.request` accepted with `child_elsewhere: true`: the hub placed the child on
another device with room (§4.6.2; `05-runner.md` §13), the requesting runner keeps a record of it instead of starting
it (implementation step 4).
While the feature `placed_test_runs` is on, a `test.run`'s VM is placed by the hub (WORK-START with the kind `run`, ADR-1776): on the least loaded eligible device, the session's own device by the same path; the hub takes no copy of its workspace (`13-work-vm.md` §12.2a).
For the test run this ends the deviation of E-78 (the owner's sharpening of 2026-12-22) that ML-19 of `runner-host-inventory.md` names, once the switch is on; it ships off in `dev`, `stg` and `prd`, and while it is off the test run stays on the session's device and the deviation stays open.

## 9. Operation types (formal rules)

General: `params` schema in `contracts/ops/<type>.json`; violations → `params_invalid` with JSON pointers.
`repo` = `owner/name` matching `^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$`; branch names follow
`git check-ref-format --branch` rules (implemented without git: no `..`, no ASCII control chars, no `~^:?*[\`,
no leading `-` or `/`, no trailing `/` or `.lock`, no `@{`, ≤ 200 chars).
Workgroup settings (`settings.workgroup`
event): `repositories` allow-list (exact `owner/name`, lowercased; optional: empty, the default, allows every
repository the task's GitHub identity reaches, ADR-054), `protected_branches` patterns (default
`[]`: the platform protects no branch on its own, GitHub's branch protection of the repository applies, ADR-079 §3,
interpretation A17), `pr_draft_default` (true), and optionally (KOR-51, ADR-094 §§5–6) `merge_criteria
{passed_verdicts, verdict_profile, checks_green, github_approvals}` (defaults 0, `review`, false, 0: no criterion of
the workgroup beyond GitHub's own rules) and `separate_duties` (false), and `fixed_tasks` (CI-04, ADR-670: repository → its fixed task,
default none; the CI area drives the platform browser of `agent-ci setup` only for the main session of such a task,
`16-ci-runners.md` §17.9).
Whatever the criteria say, `github.merge` and auto-merge always apply the review rule and the light-check rule of ADR-1153; the criteria only add to them.
Since WP-29c (ADR-1932, amendment of 2026-12-21) the hub's merge executor applies both for `github.merge`; the device's auto-merge attempt until #1938 (WP-29a), and the pre-check of a runner of version 6, or of version 7 before WP-29c (the version is not raised, so the hub cannot tell them apart), still refuse with `review_rule=<code>` or `checks_rule=<code>`.
Since #2106 (2026-12-22) the runner holds no `checks_rule` module any more: #1938 (WP-29a) removed the device's auto-merge attempt, its last caller.
Repository-level checks: `repo` (and the upstream of `github.rebase`) in the
allow-list when the list is not empty (`repo_not_allowed`) and accessible with the task's GitHub identity - the task
owner's records, the owner's own connection only where the owner released it to the workgroup, never the person whose
instruction started the turn (KONZEPT E-72, ADR-636, which replaces HOT-14's acting user here; `05-runner.md` §12 step
3; `github_not_connected`, `repo_not_accessible` - the latter is held with one next step, below).
`github.list_repositories` marks every entry `allowed` when the
list is empty.
Retry: retryable failures (network, GitHub 5xx, 429, secondary rate limit) are retried
by the runner inside the same operation: 3 attempts, delays 2 s, 8 s, 30 s (respecting `Retry-After`); then
`failed` with `retryable:true`, which releases the dedupe slot.
GitHub identity (KOR-47, ADR-078 §§2–4): every `github.*` type except `github.request_connection` takes
`github_identity` (an identity record ID).
Before the type's own checks the runner resolves the identity the operation
acts with – the parameter, the session's, the task's, the workgroup's default, the organization's default, for the
writes of a task's branch (`github.commit`, `github.push`, `github.rebase`, `github.create_branch`,
`github.create_pull_request`, `github.merge_base`) an identity that signs (a company record's GitHub App counts as one:
GitHub signs its commits, ADR-681 section 4) and may write the repository itself (not only through its fork) while the own primary identity does not sign (FIX-03), the own primary identity of the task owner while the owner released it to the workgroup (ADR-636, E-72 point 1B), the operator's account – among
the identities that human (the task owner, whoever instructs) may use (own records,
company records of the task's organization, the operator's account for members of its organization).
An explicit
choice (parameter, session, task) the human may not use is `identity_forbidden` (not held); one whose record is gone or
does not open is `github_not_connected` and held below; without any usable identity the operation is held for the
connection - on a device that may hold the task owner's credential key (a `cred` reader of the owner in the
verified logs); on any other device that connection can never arrive, and the operation is rejected at once with
`identity_unavailable` naming the cause and the repair (ADR-082 section 9.1).
The human of ADR-078 is the task owner
(ADR-636, KONZEPT E-72), whoever started the turn; the owner's own records act only while their sealed body releases
them to the session's workgroup (`use.wgs`, `agent-platform credentials release-github`), else they are skipped, and
without another identity the operation is rejected `identity_unavailable` with that remedy (not held); they act only
while the owner still writes in the workgroup by the verified log, else the operation is rejected `identity_unavailable`
(`owner_left`, not held) before GitHub is asked; an explicit choice of another person's own account is
`identity_forbidden`, counted and alerted (`runner.alert github_identity_foreign`, ADR-628); a default whose record does
not open holds the operation.
Idempotency key (KOR-28): the dedupe fields of a type apply whether or not the session passes a key, so a new key
never repeats an operation.
The key only marks a repetition as the same request: the same key with the same content
is a duplicate by the fields; for a type with dedupe fields, the same key for other content of the same task and
type, while an earlier operation with that key holds its slot (`accepted`, `executing` or `succeeded`, same epoch,
within the type's window), is rejected by the runner with `params_invalid` (pointer `/idempotency_key`) and
registered as `rejected`.
A type without dedupe fields has a slot only with a key (`{idempotency_key, task}`, 24 h);
any repetition with that key is a duplicate.
There is no
way to repeat an operation on purpose inside its window; a repetition is possible once the window ended or the
original released its slot (`failed`, `expired`), or with other content (e.g. another comment text).

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), last steps of
> P7): for the sealed parameters of `workvm.*`, `test.run`, `browser.*` and `subagent.*` - for example the `purpose`
> and the `prompt` of `subagent.request` and `subagent.instruct` - the session's guest makes the formal checks of
> the column "Formal checks (runner)" against the same contract and hands the runner the outcome; the runner keeps
> the checks on metadata (`session_id`, `model_id`, sizes, IDs).
> The text of the task operations (`task.complete`,
> `task.mode`, `task.set_title`, `human.question`, `human.approval`, `person.request`) is sealed by the guest under
> the session key; the party open decision D-538-3 names for the session's events checks its length and writes it
> (also the `task.meta` of `person.request`, which the device seals today), and the quote check of `task.mode`
> (`mode_not_instructed`) is made by the party that verifies the prompt; the runner sees the type and the IDs.

- Type: `github.list_repositories`
  - Params: `{}`
  - Formal checks (runner): connection present
  - Dedupe fields: –
  - Window: –
  - Result: `{repositories:[{repo,default_branch,private,allowed}]}`
- Type: `github.checkout`
  - Params: `{repo,ref?}`
  - Formal checks (runner): allow-list (when set); `ref` branch/tag/sha syntax; archive ≤ 512 MiB
  - Dedupe fields: repo, ref (resolved sha), session
  - Window: 10 min
  - Result: `{repo,commit_sha,dir:"repos/<owner>/<name>",files,bytes}` (`dir` in lower case: GitHub names are case-insensitive); tarball via REST, extracted into the session workspace (regular files only; a `100755` file keeps its execute bit, `0700`, every other file `0600`; HOT-62)
- Type: `github.bundle`
  - Params: `{repo,ref?,base?,github_identity?}`
  - Formal checks (runner): allow-list (when set); `ref` and `base` branch/tag/sha syntax, both resolved in `repo` (`not_found`); GitHub's answer ≤ 512 MiB
  - Dedupe fields: –
  - Window: –
  - Result: `{repo,head_sha,base_sha?,path:"bundles/<owner>/<name>/git.bundle",objects,bytes}`: one Git fetch (smart HTTP v2) of `ref` and `base` with their history, written as a Git bundle (refs `refs/heads/head`, `refs/heads/base`, `HEAD`) into the workspace;
    `git clone` of it in a VM of the session is a clean checkout of `ref` with the commit's file modes and the base commit, in the test VM of `test.run` the one `agent a38 run` takes;
    a commit GitHub does not serve from `repo` (`ERR not our ref`) is `not_found` (HOT-58, 05-runner.md section 12.1)
- Type: `github.get_pull_request`
  - Params: `{repo,number,brief?,body_offset?}`
  - Formal checks (runner): allow-list (when set); number ≥ 1; `body_offset` 0-262144, not with `brief: true`
  - Dedupe fields: –
  - Window: –
  - Result: `brief` true, or absent without `body_offset` (HOT-52; the default since 2026-12-09, PR 844):
    `{number,title,body:null,state,draft,mergeable,mergeable_state,review2_model?,head,base,url,files:[],comments:[],truncated,brief:true,checks?:{state}}` - the header and the state of the head's checks (as `github.get_checks`), no body, files or comments; `truncated` names a cut title only;
    without `checks` GitHub refused reading them for good (their state is unknown), a rate limit or a failure a retry may mend fails the read as any other;
    `brief: false`: `{number,title,body,state,draft,mergeable?,mergeable_state?,review2_model?,head:{ref,sha},base:{ref,sha},url,files:[{path,status,additions,deletions,patch?}],comments:[{id,author,body,created_at}],truncated,body_offset,body_next_offset}`
    (patches ≤ 1 MiB total, flagged `truncated`); `review2_model` (ADR-1882) only where the central approval policy governs Review 2 of the base: the model to start the Review 2 subagent with under the profile `review`, null while the device does not know the hub's decision yet; the result stays within 48 KiB of JSON, what a session reads in one answer:
    the body gives way first, to a part of at least one character from `body_offset` on that `body_next_offset` continues (null at its end; not `truncated`), then the newest comments (the last one cut instead of left out), the last files and the title (`truncated`);
    `body_offset` alone asks for the full answer, `brief: true` with it is `params_invalid`;
    with `body_offset` above 0 the answer continues the body only - one read of the pull request, `files` and `comments` empty;
    `mergeable` `true`/`false`/`null` – GitHub computes it asynchronously: an open pull request read with `null` is answered with `null`, which means "being checked", never "no conflict" (KOR-48, ADR-084 §2)
    Every answer reads the pull request once (ADR-2032).
    `hub_read_at?` (ADR-1417 addendum of 2026-12-21, contract change `HUB-PULL-STATE`): only in a brief answer the hub's state of a core pull request gave (`GET /v1/device/core-pulls/{owner}/{name}/{number}`, `kept` true), the time of that state, at most 120 s before the read.
    Such an answer made no request to GitHub, and its `mergeable_state` is the hub's display word (`dirty`, `draft`, `unstable`, `clean`; `unknown` when closed).
    A guest without `HUB-PULL-STATE` gets the answer without `hub_read_at`.
- Type: `github.create_branch`
  - Params: `{repo,branch,from}`
  - Formal checks (runner): allow-list (when set); branch syntax; not protected
  - Dedupe fields: repo, branch
  - Window: 24 h
  - Result: `{branch,sha}` (409, or 422 "Reference already exists", at GitHub ⇒ `branch_exists`, non-retryable; a retry that finds the branch at the resolved commit succeeds)
- Type: `github.commit`
  - Params: `{repo,branch,message,paths?,github_identity?,author?,committer?,co_authors?,signing?,merge?,decisions?,allow_empty?}`
  - Formal checks (runner): allow-list (when set); branch not protected; message 1–4096 chars without a trailer-like line `co-authored-by:`, `signed-off-by:` or `committed-by:` (any case, leading spaces allowed;
    `params_invalid` pointer `/params/message`) and without a name of a vendor or model of AI or a generated-with footer (the name rule, ADR-657: `params_invalid` pointer `/params/message`, message `vendor_names=<codes>: …` with line and column, after the identity resolution and before anything is written;
    a co-author trailer the platform builds from a GitHub login that reads as such a name is refused the same way, with the login and the cause in the message and the pointer `/params/co_authors`, or `/params/github_identity` when the session listed no co-author and the trailer is the acting person's in a commit of a company account);
    `author`/`committer` identity IDs usable by the task owner (ADR-636) (`identity_forbidden`; record missing `identity_unavailable`); `co_authors` user IDs of humans who gave delivered prompts of the task, each at most once, each with an own primary identity that is no copy of the operator's account (`identity_unavailable`;
    in a commit of a company account the person of the turn - the task owner for a typed turn or a turn without one known person, ADR-636 - is named first without being listed, and only when such an identity exists that is not the committing account - else without a trailer, never refused, ADR-113 section 3);
    `signing` `key`/`none` (FIX-03: default `key` - signed with a key of the committer's GitHub account, the committer record's own or another record's of the same account (FIX-02), or for a GitHub App as company account by GitHub itself: the App's commit is created without author, committer and signature and GitHub signs it as `<slug>[bot]` (ADR-681);
    without one `identity_unavailable`, never unsigned; `none` only while the workgroup setting `unsigned_commits` is true, else `identity_forbidden`; both refusals name the identity to use - one the task owner may act with that holds a key and may write the repository, itself first, else through its fork (HOT-33) - or what a person can do;
    `none` refused for a committer whose commits are signed names to commit without it); without `github_identity`, a choice or a default, an identity that signs and may write the repository is preferred over the human's primary record when that one does not sign (`identity._preferred`); paths relative, no `..`, not under `.git/`; files ≤ 10 MiB each, ≤ 500 files, ≤ 50 MiB total;
    deterministic secret patterns (PEM private keys, `ghp_`/`gho_`/`ghu_`/`github_pat_`, `sk-ant-`, `sk-or-`, `AKIA[0-9A-Z]{16}`) ⇒ `secret_detected`
  - Dedupe fields: repo, branch, parent sha, local tree sha
  - Window: 24 h
  - Result: `{commit_sha,parent_sha,tree_sha,files_changed}`; **one** workspace export snapshot of `repos/<owner>/<name>` is taken into a runner scratch directory before registration; parent = current head of `branch` at GitHub at check time, or the checkout commit if the branch does not exist yet;
    blob and tree IDs are computed locally in git object format (no git binary), in the repository's object format: SHA-1 (40 hex digits), or SHA-256 (64) for a repository created with `--object-format=sha256` - the format of the parent's ID from the snapshot and the parent tree listing; **modes** (HOT-62): a file gets its workspace mode (`100755` when its owner execute bit is set, else `100644`;
    `chmod` sets and removes it) and a change of the mode alone is a change - for a file the parent already has only while the directory holds git's modes (its latest import by `github.checkout` or `github.merge_base` ran with a guest that keeps them), else it keeps the parent's mode; a guest that names no modes keeps the parent's modes and makes new files `100644`;
    links (`120000`) and submodules stay as they are; the secret scan runs on the snapshot; the executor commits exactly that snapshot via the Git Data API and verifies that GitHub's tree SHA equals the local one (`tree_mismatch` otherwise); a snapshot without a change against the parent (`files_changed` 0) is rejected at the check with `no_changes` (not retryable;
    registered as locally rejected without a dedupe slot, nothing reaches GitHub) unless `allow_empty` is `true` (const): then the commit keeps the parent's tree, no tree is posted, `files_changed` is 0 - the signed initial commit a task opens its draft pull request with before it writes code (DRAFT-PR); **no ref update**;
    the commit carries author and committer as `<login> <<id>+<login>@users.noreply.github.com>` with one runner time (UTC, seconds; committer default the acting identity, author default the committer), the co-authors as `Co-authored-by:` trailers after a blank line, and with `signing:"key"` the SSH signature (namespace `git`) of the committer identity over exactly that commit object (`signature`;
    KOR-47) - except a GitHub App's commit, which names neither author, committer nor signature and is signed by GitHub (ADR-681); **merge commit** (`merge: true`, KOR-48, ADR-084 §4): never with `paths`; needs the session's pending preparation (`github.merge_base`) of the repository for this branch whose head is still the branch head (`merge_outdated`);
    two parents `[head, base tip]`, result `merge_parent`; the tree is the head's tree changed by the snapshot, the merged modes (where the directory holds git's modes the workspace's mode of a merged file stands, HOT-62; a file decided `base` takes the base's entry) and the merge result of the entries the workspace never holds (protected names, links, submodules;
    for a `protected` conflict the decided side); every cleanly merged path must hold its merge result and every conflict without markers needs a matching `decisions` entry `{path, choice: head|base|deleted|edited}` (`conflicts_unresolved`); conflict markers (`<<<<<<<`, `|||||||`, `>>>>>>>`, exactly `=======` in a conflict file;
    a `<<<<<<< `/`>>>>>>> ` pair in other new content) that the head's and base's versions do not already contain refuse it (`conflict_markers`); limits, secret scan and upload only for new content; an unchanged tree is allowed; a normal commit while a merge of the repository is pending or committed but not pushed in the session is `merge_pending`
- Type: `github.push`
  - Params: `{repo,branch,commit_sha}`
  - Formal checks (runner): allow-list (when set); branch not protected; with any merge rule of the workgroup (KOR-51, ADR-094 §6) not the repository's default branch (`branch_protected`); commit created by an earlier `github.commit` of this task; fast-forward only (`non_fast_forward`)
  - Dedupe fields: repo, branch, commit sha
  - Window: 24 h
  - Result: `{branch,sha,url,commits}` (ref update without force; creates the branch ref if missing); `commits` (FIX-03): `[{sha,verification:{verified,reason}}]` - GitHub's `commit.verification` of every commit of the task the push brought onto the branch, newest first (empty when the branch was at the commit already)
- Type: `github.create_pull_request`
  - Params: `{repo,head,base,title,body?,draft?}`
  - Formal checks (runner): allow-list (when set); title 1–256; title and body first by the name rule (ADR-657: no name of a vendor or model of AI, no generated-with footer, no co-author trailer of AI; `params_invalid` pointer `/params/title` or `/params/body`, message `vendor_names=<codes>: …` with line and column);
    body ≤ 65536 and the comment gate's visible rule (ADR-382: a new pull request needs a summary, so a missing or empty `body` is refused, and its text carries no review;
    its text and its title carry no A38 review marker, no local CI report marker, no review record title `First review with`, `Second review with`, `Erster Review mit`, `Zweiter Review mit` and no review result (`text_rules.pull_shape` for both, KONZEPT E-80; the title with the pointer `/params/title`);
    after the summary the sections `Production impact` and `Depends on` may be visible, each once and at most six sentences or lines, ADR-702,
    and are required - with the title prefix, and `Production impact: none — docs only` for a Markdown-only pull request read from GitHub's compare of base and head -
    where the repository's `CONTRIBUTING.md` requires them, ADR-702 amendment of 2026-12-14 (`section_missing`, `docs_only_impact`, `title_prefix`; a file list that does not read is `upstream_error`);
    each section shows every line its `CONTRIBUTING.md` names for it (the lines `Lines of`, those of the pull request template) once as `- <name>: <answer>`, with an answer that is no placeholder and a `none` with a reason of at least three words,
    a Markdown-only pull request only in a `Depends on` it shows, ADR-702 second amendment of 2026-12-14 (`section_line_missing`, `section_line_repeated`, `section_line_empty`, `section_line_none_reason`, each naming every line it concerns);
    `params_invalid` pointer `/params/body` or `/params/title`, message `comment_rules=<codes>: …`); head not protected; `draft` default from settings;
    an effective `draft` other than `true` (also from `pr_draft_default` false) is `rights_denied` with `ready_rule=new_pull_not_draft: …` and the pointer `/params/draft`, after the text rule: a new pull request is always a draft (ADR-1298)
  - Dedupe fields: repo, head, base
  - Window: 7 days; additionally, if the executor finds an open PR with the same head/base at GitHub, the operation ends `succeeded` with that PR and `result.existing:true`, and MCP reports `status:"duplicate"` - unless the session opened it itself:
    the identity's own account is its author and GitHub's `created_at` lies in the span of an operation of the session that may have sent its `POST` without getting the answer, then without `existing` (05-runner.md section 12.1); CI counts only a result without `existing` (16-ci-runners.md section 17.3)
  - Result: `{number,url,id,draft}`
- Type: `github.comment`
  - Params: `{repo,number,body,a38_review?}`
  - Formal checks (runner): allow-list (when set); body 1–65536; the name rule first (ADR-657, as for `github.create_pull_request`, also for an A38 review comment and a local CI report); the comment gate (ADR-382): the visible rule, or the format check of the comment's kind (A38 review comment, local CI report);
    `params_invalid` pointer `/params/body`, message `comment_rules=<codes>: …`, registered as a local rejection
  - Dedupe fields: repo, number, sha256(body)
  - Window: 24 h
  - Result: `{comment_id,url,a38?}`; `number` is an issue **or** a pull request (GitHub's issue comment endpoint serves both; KOR-25); `a38_review: true`, and every body with the A38 review marker (ADR-382), posts only a comment the A38 guard would count, else `params_invalid` with the guard's reasons (FIX-02, 05-runner.md section 12.1);
    a text with a review record title (`First review with`, `Second review with`, `Erster Review mit`, `Zweiter Review mit`) and without the machine block is refused by the gate with the guard's reason for a missing marker;
    every body with the local CI report marker anywhere, also inside code, posts only a report the A38 guard's report gate would accept as the author's report of the pull request now - the trusted `.github/a38.json` of the base, `verify_report` and the report's facts, in enforce mode its order to the defect-free Review 1 of the head -, else `params_invalid` with the guard's reasons;
    a repository without `.github/a38.json` is refused with the guard's `not_configured` sentence, adopter of A38 or not (KONZEPT E-80, `agent_runner.github.a38_report`); a marker counts in the raw text, also inside code, as the guard reads it;
    every pass lane of an A38 review comment names the model its review session ran with - `provider`, `model` (the catalog label) and `model_number` (the model ID) of a subagent session of the task as the hub records it -, else `params_invalid` (`a38_models: …`), and an unreadable hub is `upstream_error` (KONZEPT E-80, `agent_runner.github.a38_models`);
    those three checked texts, only in the record's title, lane and machine-block lines, are the one exception of the name rule
- Type: `github.rebase`
  - Params: `{repo,branch,onto,upstream?,expected_sha?}`
  - Formal checks (runner): allow-list (when set) for `repo` and the upstream, given or the fork's parent (`repo_not_allowed`); branch not protected; `repo` a fork with the right to push, `upstream` its parent (`merge_unsupported`); the branch head created by this task (`not_found`) and equal to `expected_sha` (`non_fast_forward`);
    `onto` in the upstream (`not_found`), its tip fixed for every attempt
  - Dedupe fields: –
  - Window: –
  - Result: `{branch,onto,upstream,old_sha,new_sha,base_sha,commits,up_to_date,url,written?}`: the branch's commits replayed onto the tip of `onto` the check read (`base_sha`; a repeated attempt writes the same commits), each signed (an identity whose commits cannot be signed is refused at the check, FIX-03);
    `written` when the branch was moved: `[{sha,verification:{verified,reason}}]`, GitHub's verification of each commit written, newest first (FIX-03); a conflict is `conflicts_unresolved` and moves nothing; the ref is moved with force only while still at the head read (lease, `non_fast_forward`) (FIX-02, 05-runner.md section 12.1)
- Type: `github.list_issues`
  - Params: `{repo,state?,labels?,sort?,direction?,per_page?,page?}`
  - Formal checks (runner): allow-list (when set); `state` `open`(default)/`closed`/`all`; `labels` ≤ 20 names (1–100 chars, no comma, no control character; only issues carrying all of them); `sort` `created`(default)/`updated`/`comments`; `direction` `desc`(default, newest first)/`asc`; `per_page` 1–100 (30); `page` 1–1000 (1)
  - Dedupe fields: –
  - Window: –
  - Result: `{issues:[{number,title,state,state_reason,author,labels,assignees,comments,created_at,updated_at,closed_at,url}],next_page,truncated,note?}`: one page of **issues** - `per_page` and `page` count issues, pull requests (which GitHub lists among the issues) are left out and do not count (HOT-09);
    the runner reads GitHub's list from its start in pages of 100 until the page is filled and one more issue is seen or the list ends, so a page is empty only when there are no further issues and paging lists every issue once; `next_page` = `page`+1 while another issue follows (`null` on the last page);
    flood limit 10 GitHub pages per operation: a page not filled by then is answered with what was found, `truncated: true`, `next_page: null` and a `note` on how to go on (labels, state, `direction`); a page cut by the result budget gets a `note` too (smaller `per_page`);
    entries that break the result contract are left out (they keep their place in the count) and titles cut to 1024 chars (`truncated`)
- Type: `github.get_issue`
  - Params: `{repo,number,comments_page?,comments_per_page?,body_offset?,comment_offset?}`
  - Formal checks (runner): allow-list (when set); number ≥ 1; `comments_page` 1–100000 (1) with `comments_page` × `comments_per_page` ≤ 100000; `comments_per_page` 1–100 (100); `body_offset` 0–262144 (0); `comment_offset` 0–262144 (0) only with `comments_per_page` 1 and not above 0 with a `body_offset` above 0
  - Dedupe fields: –
  - Window: –
  - Result: `{number,title,body,state,state_reason,author,labels,assignees,created_at,updated_at,closed_at,url,pull_request,comments_total,comments:[{id,author,body,created_at}],comments_next_page,truncated,body_offset,body_next_offset,comment_offset?,comment_next_offset?,note?}`: one page of comments, oldest first;
    the result stays within 48 KiB of JSON, what a session reads in one answer: the body gives way first, to a part of at least one character that `body_next_offset` continues (not `truncated`), then the newest comments of the page (`truncated`, `note`);
    the last one is cut instead of left out (on a page of several with `note` as well), and on a page of one comment its text starts at `comment_offset` and goes on with `comment_next_offset`, not `truncated`;
    `body_offset` (0-262144) starts the body there, above 0 without reading comments;
    `pull_request:true` when the number is a pull request (read it with `github.get_pull_request`)
- Type: `github.create_issue`
  - Params: `{repo,title,body?,labels?}`
  - Formal checks (runner): allow-list (when set); title 1–256; body ≤ 65536; title, body and labels by the name rule (ADR-657, as for `github.create_pull_request`; pre-check `text_gate.issue_checked`); labels as above (GitHub sets labels only for accounts with push access and drops them silently otherwise)
  - Dedupe fields: repo, sha256(title), sha256(body, empty when left out)
  - Window: 24 h
  - Result: `{number,url,id}`
- Type: `github.update_issue`
  - Params: `{repo,number,state?,state_reason?,title?,body?,labels?}`
  - Formal checks (runner): allow-list (when set); number ≥ 1; at least one of `state`, `title`, `body`, `labels` (`params_invalid`); `state` `open`/`closed`; `state_reason` only together with a fitting `state` (`reopened` with `open`, `completed`/`not_planned` with `closed`); title 1–256; body ≤ 65536; title, body and labels by the name rule (ADR-657, pre-check `text_gate.issue_checked`);
    `labels` replaces every label of the issue (`[]` removes all); on a pull request's number only `state` (it closes or reopens the pull request), any other field `not_found` with nothing changed (a pull request's title, text, labels and draft state are `github.update_pull_request`'s)
  - Dedupe fields: – (setting values is idempotent)
  - Window: –
  - Result: `{number,url,state,state_reason,title,labels}`
- Type: `github.update_pull_request`
  - Params: `{repo,number,title?,body?,draft?,labels?}`
  - Formal checks (runner): allow-list (when set); number ≥ 1; at least one of `title`, `body`, `draft`, `labels` (`params_invalid`); title 1–256; title, body and labels by the name rule (ADR-657);
    body ≤ 65536 and the comment gate's visible rule (ADR-382, as for `github.create_pull_request`, also the rule of KONZEPT E-80 for the text and a given `title`: no A38 marker, no review record title, no review result, `text_rules.pull_shape`, pointer `/params/title` for the title);
    the required parts of the repository's rule (CONTRIBUTING.md "Pull request text" at the pull request's base branch, ADR-702 amendment of 2026-12-14) judge only the parts the operation sets:
    a `title` alone is judged as a title (`title_prefix` only, pointer `/params/title`; a text that breaks the rule does not hold back a fix of the title),
    a `body` must keep the whole rule (`section_missing`, `docs_only_impact`, and the lines of the sections as for `github.create_pull_request`: `section_line_missing`, `section_line_repeated`, `section_line_empty`, `section_line_none_reason`; pointer `/params/body`), an update of `labels` or `draft` alone is not judged;
    Markdown-only is read from `GET /repos/{r}/pulls/{n}/files` (at most five pages; a list past them is cut) checked against the pull request's `changed_files` (a shorter list may be cut: not Markdown-only);
    500 or more `changed_files` are not Markdown-only without a read (the guard's ceiling, `readme_only.MAX_FILES`); a release pull request of the release automation (`develop` → `staging`, `staging` → `main` from the repository's own branch, opened by a bot) is exempt;
    a rule or file list that cannot be read is `upstream_error` (`FILES_UNREADABLE` for the files), a pull request GitHub does not know whose rule needs the sections `not_found`; `draft` `true` turns the pull request into a draft, `false` marks it ready for review;
    `false` on a draft is decided by the hub, never by the runner (WP-29b of ADR-1932, ADR-1939): a runner that announces `ready.hub` reads the pull request in the pre-check (`text_gate.ready_checked`, a read that fails `upstream_error`)
    and names it in the registration as `ready_target` (`{wanted, repo, number, head_sha, pull: {epoch, tag}, actor?: {id, login}}`, only to a hub with `limits.api` 9; `actor` the GitHub account the operation acts as);
    the hub's check H3e (`agent_hub.operations.readying`) takes the pull request from its own records of the task
    (`hub.core_pull_task`, as H3d reads it, under every key epoch) and decides from its own facts of exactly the head,
    whoever asks (ADR-1905): a pull request the session's task works on, an open draft at that head, no person's
    draft hold as ADR-1905 reads it (only a person's Ready ends a person's `convert_to_draft`; the `actor`'s, bots'
    and apps' draft events hold nothing, `hubfacts.READY_HOLD`), a Review 2 model it could decide, Review 1 and a
    clean Review 2 of the head with that model;
    a refusal is `rejected` `rights_denied` with `ready_target: {refused: <reason>}`, which the session reads as
    `ready_rule=<reason>` (`not_own`, `not_coordinated`, `not_open`, `stale_head`, `facts_unavailable`, `draft_hold`,
    `review_unreadable`, `review1_missing`, `review2_defects`, `review2_missing`, `hub_writer_unavailable`,
    `replayed`); an accepted one records the hub's Ready intent, which the hub's writer carries out
    (`agent_hub.prflow.ready`), and the device writes nothing - the result still shows the draft;
    a registration without `ready_target` is refused `params_invalid` from a runner that announced `ready.hub`, and `runner_outdated` from any other runner below version 7 or of an unknown version (H3e, ADR-1932 amendment of 2026-12-22 point 3); towards a hub below `limits.api` 9 a runner of WP-29b refuses `false` on a draft with `ready_rule=hub_outdated` before any write;
    the registration of an older runner of version 7 or later passes as before and keeps its own Ready rule on the device: there `false` on a draft passes only the Ready rule (ADR-1298, pre-check `text_gate.ready_checked` and again in the executor right before the mutation): a valid Review 1 and a clean Review 2 comment of exactly the current head
    (Review 2 with `defects` 0 and the model the hub decided for the base where the approval policy names one - its `review2_model`, or its preferred model while in effect, ADR-1932 -; `one_review_authors` waives nothing; or of a head the visual baseline carry of ADR-1525 keeps for it), whoever asks and also where the trusted `.github/pr-guard.json` sets `lifecycle.auto_ready` (ADR-1905);
    otherwise `rights_denied` with `ready_rule=<code>: …` and the pointer `/params/draft` (`review_unreadable` - with `decision_missing review2_models` while the device holds no decision of the hub, ADR-1882 -, `review1_missing`, `review_head_mismatch`, `review2_missing`, `review2_defects`, `review2_model`), a read that fails `upstream_error`;
    `labels` as for `github.update_issue` (replaces every label); no field closes, merges or approves – every other key is `params_invalid` (HOT-30)
  - Dedupe fields: – (setting values is idempotent)
  - Window: –
  - Result: `{number,url,title,state,draft,labels}`: the pull request after the change
- Type: `github.list_pull_requests`
  - Params: `{repo,state?,base?,sort?,direction?,per_page?,page?}`
  - Formal checks (runner): allow-list (when set); `state` `open`(default)/`closed`/`all`; `base` branch syntax; `sort` `created`(default)/`updated`; `direction`, `per_page`, `page` as for `github.list_issues`
  - Dedupe fields: –
  - Window: –
  - Result: `{pull_requests:[{number,title,state,draft,author,head,base,created_at,updated_at,url}],next_page,truncated}`
- Type: `github.request_connection`
  - Params: `{}`
  - Formal checks (runner): none; the task owner's GitHub connection is the subject (held while missing on a device that may receive it, else `identity_unavailable` at once, below)
  - Dedupe fields: –
  - Window: –
  - Result: `{login}` of the connected account
- Type: `subagent.request`
  - Params: `{purpose,prompt,model_id?}`
  - Formal checks (runner): purpose 1–200, prompt 1–32768 chars; `model_id` of the model-ID form only (else `params_invalid`); whether the model may run the hub decides alone at the registration (check H4b: outside the task's pin `params_invalid`, without a pin outside the catalog of every access kind `model_not_allowed`; ADR-1882 amendment of 2026-12-22, rule E-76)
  - Dedupe fields: parent session, sha256(purpose‖prompt)
  - Window: 10 min
  - Result: `{session_id}` (hub creates the child session; H4 limits are the hub's settings depth, running children per task and children per task, ADR-088 §2, `limit_exceeded`; the request is the child's first instruction, `instruction_id` = its operation ID)
- Type: `github.request_connection`
  - Params: `{}`
  - Formal checks (runner): none; the task owner's GitHub connection is the subject (held while missing on a device that may receive it, else `identity_unavailable` at once, below)
  - Dedupe fields: –
  - Window: –
  - Result: `{login}` of the connected account
- Type: `subagent.request`
  - Params: `{purpose,prompt,model_id?,github_identity?,profile?}` (`github_identity`: the child session's identity, usable by the task owner, else `identity_forbidden`; KOR-47; `profile`: the child's rights profile, within the requesting session's effective rights and never the built-in `orchestrator` (ADR-320 §3) or `task_orchestrator`;
    for the main session of an `orchestrator` task checked against its ceiling without the computed `task_orchestrator` (ADR-1012 §2), else `rights_denied`, ADR-094 §1 – registered as `child_profile`)
  - Formal checks (runner): purpose 1–200, prompt 1–32768 chars; `model_id` of the model-ID form only (else `params_invalid`), under every `profile`;
    whether the model may run the hub decides alone at the registration (check H4b): it admits the reviewer of ADR-1882 decision 4 and a model of the task's pin, without a pin a model of the catalog of some access kind, else `params_invalid` for a pinned task and `model_not_allowed` for one without a pin (ADR-1882 amendments of 2026-12-21 and 2026-12-22, rule E-76);
    without it, a subagent of an `orchestrator` task at any depth prefers the organization's `executor_model` - a preference, not required (`session.requested_by_role`, ADR-1012 §4) - and a subagent below one whose request named its own model follows that one, unless a person chose the task's model, which it then runs on; a `model_id` of the request is required -
    the child runs it unless the hub decides another in its place (the base's `review2_model` of ADR-1882 amendment of 2026-12-23, named as `child_model` of the registration answer, which the child runs, required)
  - Dedupe fields: parent session, sha256(purpose‖prompt)
  - Window: 10 min
  - Result: `{session_id}` (hub creates the child session; H4 limits are the hub's settings depth, running children per task and children per task, ADR-088 §2, `limit_exceeded`; the request is the child's first instruction, `instruction_id` = its operation ID)
- Type: `subagent.instruct`
  - Params: `{session_id,prompt}`
  - Formal checks (runner): prompt 1–32768 chars; runner pre-check: `session_id` is a child of the requesting session in the same task that has not ended (else `rejected` `not_found`; the hub cannot read the parameters); a suspended child is resumed, so the measured room of its VM is checked (`limit_exceeded`; no number of running children, ADR-075 addendum 2) (ADR-088 §1)
  - Dedupe fields: – (idempotency key only)
  - Window: –
  - Result: `{session_id,instruction_id}` once the child's guest registered the prompt (`prompt_id` = operation ID, the child's sender line); instructions of one child are handed over one at a time in the order of their creation, one per turn (the next waits until the previous one was accepted and its turn ended); a suspended child is resumed first; a child that ended meanwhile ⇒ `not_found`
- Type: `subagent.stop`
  - Params: `{session_id}`
  - Formal checks (runner): runner pre-check as `subagent.instruct` (without the limits) (ADR-088 §1)
  - Dedupe fields: – (idempotency key only)
  - Window: –
  - Result: `{session_id,state:"stopping"|"stopped"|"failed"}`: the child is stopped; `stopping` while its guest cannot be reached
- Type: `github.list_identities`
  - Params: `{}`
  - Formal checks (runner): none (KOR-47)
  - Dedupe fields: –
  - Window: –
  - Result: `{acting_user,current,identities:[{id,login,owner_kind,owner_id,primary,signing,source}],co_authors:[{user_id,login}]}`: `acting_user` is the task owner (the name stays for the contract, ADR-636);
    the identities the task owner may use in this task that the device can open (`source` `own`, `task_org`, `operator`), the one the resolution picks now (`current`, null when none) and the humans that may be named as co-authors; `signing`: the identity's commits are signed (own key, or a key of the same GitHub account, FIX-02; a GitHub App as company account, whose commits GitHub signs, ADR-681;
    whether it may write a given repository is decided per repository by its installation, `identity.may_write`/`app_writes`, FIX-03); the records of the user and of the organizations whose records the user may use are listed at the hub on every call (FIX-03)
- Type: `github.list_commits`
  - Params: `{repo,number,github_identity?}`
  - Formal checks (runner): allow-list (when set); number ≥ 1 (FIX-03)
  - Dedupe fields: –
  - Window: –
  - Result: `{commits:[{sha,verification:{verified,reason}}],truncated}`: every commit of the pull request (`GET /pulls/{n}/commits`, GitHub's order, oldest first) with GitHub's `commit.verification`; `reason` is GitHub's word (`valid`, `unsigned`, `unknown_key`, ...), `unknown` when GitHub names none; `truncated` when GitHub's limit of 250 listed commits was reached
- Type: `github.get_job_logs`
  - Params: `{repo,run_id?,ref?,number?,job?,github_identity?}`
  - Formal checks (runner): allow-list (when set); exactly one of `run_id` (≥ 1), `ref` (`ref` syntax), `number` (≥ 1) (`params_invalid`); `job` 1–100 chars (ADR-552)
  - Dedupe fields: –
  - Window: –
  - Result: `{head_sha,runs:[{id,name,event,status,conclusion,run_attempt,html_url}],jobs:[{id,run_id,name,conclusion,html_url,steps:[{name,conclusion}],log:"read"|"missing"|"skipped",excerpts:[{line,text}],cut}],truncated}`: the run `run_id`, or the newest runs of the head of pull request `number` or of the commit `ref` names (`GET /actions/runs?head_sha=`, at most 20;
    an unknown run or ref is `not_found`), and of their jobs the failed ones (finished with a conclusion other than `success`, `neutral`, `skipped`; whose name contains `job`, any case), at most 20, each with the steps that did not succeed and the excerpts of its log (`GET /actions/jobs/{id}/logs`, the redirect to the plain text log followed without the token;
    at most 64 MiB read) around the failure lines - `##[error]` annotations, Python tracebacks, pytest's failure sections, summary and assertion lines, exception lines, the 25 lines before an exit code, the lines before a time limit; without any of them the last 40 lines;
    time prefixes and colours removed, a line cut at 400 characters, at most 150 lines and 12 KiB per job, the first windows and the last ones kept (`cut` when something was left out) and 96 KiB in all (a job whose turn finds less than 3 KiB left is `skipped`); `missing`: GitHub no longer has the log; `truncated` when runs, jobs or logs were left out (`github.joblogs`, `github.actions`)
- Type: `github.rerun`
  - Params: `{repo,run_id,failed_only?,github_identity?}`
  - Formal checks (runner): allow-list (when set); `run_id` ≥ 1; pre-check: the run exists (`not_found`), has finished (`rights_denied` otherwise) and belongs to a pull request of the session's task - one its `github.create_pull_request` operations opened or found (this device, then the hub's registration of the task's operations), read at GitHub:
    its head repository is the run's and its head branch or head commit the run's, each compared only when both sides name one (a deleted fork's `null` repository matches nothing); the run's own `pull_requests` list is never trusted (`rights_denied` otherwise) (ADR-552)
  - Dedupe fields: repo, run_id, run_attempt (read by the pre-check), jobs (`failed`/`all`)
  - Window: 24 h
  - Result: `{run_id,run_attempt,failed_only,html_url}`: `POST /actions/runs/{id}/rerun-failed-jobs` (`failed_only`, default `true`) or `…/rerun`; `run_attempt` is the attempt the re-run starts; an attempt that already rose (an earlier attempt of the operation started the re-run) is success without a second request; GitHub's `403` without an access step, `409` and `422` ⇒ `rights_denied`
- Type: `github.workflow_dispatch`
  - Params: `{repo,workflow,ref,inputs?,github_identity?}` (`workflow`: a file name below `.github/workflows/`, `.yml` or `.yaml`, no path; `ref`: a branch; `inputs`: at most 10 names of `[A-Za-z_][A-Za-z0-9_-]{0,63}`, each with a text of at most 1000 characters)
  - Contract (`contracts/workflow-dispatch.json`, applied by the params schema; guest and runner validate it alike, `params_invalid` with the field's pointer): the pair of `repo` (any case) and `workflow` (exactly) is an entry of the allowlist (`$defs/allowed`);
    the hard deny (`$defs/workflow`: a file name holding `deploy`, `release`, `prd`, `prod`, `production` or `publish`, any case; no entry lifts it); `ref` (`$defs/ref`) never `develop`, `staging`, `main` or `master` in any case, never a name that starts with `refs/`, `heads/`, `tags/` or `remotes/` (any case) and never a text of 7-64 hex digits (ADR-1259, rule E-76).
  - Formal checks (runner): allow-list (when set); a protected branch of the settings `branch_protected`.
    Pre-check: the open pull requests whose head is the branch `ref` of `repo` itself (`GET /pulls?head=<owner>:<ref>&state=open`), named to the hub as link tags (`dispatch_pull`, section 8.3); heads that differ `rights_denied`, a missing branch `not_found`;
    whether one of them is the task's is the hub's decision (H4c, rule E-76): `rights_denied` otherwise, also for a branch without a pull request;
    the workflow file exists on the pull request's head commit (`not_found`) and names the trigger `workflow_dispatch` outside a comment (`rights_denied`);
    whether the file is one the repository's default branch held as its own state, never the pull request's base, is the fact `dispatch_pull.workflow` (ADR-1259 amendment of 2026-12-21), read from GitHub's comparisons of the default branch and the head in both directions:
    the branch added it `new`; the branch changed it, or left the default branch at a commit the default branch never held (off its first-parent chain), `changed`; otherwise `same`; a comparison that cannot tell fails (`not_found`, `size_exceeded`, `invalid_response`);
    the hub refuses `changed` and `new` (H4c, `rights_denied` with the reason `workflow_changed`/`workflow_new`: a person dispatches a changed or new workflow); the device refuses nothing by it
  - Dedupe fields: repo, workflow, ref, head_sha (the pull request's head commit, read by the pre-check), inputs (sha256 of the body JSON of `inputs`, of `{}` when left out)
  - Window: 10 min
  - Result: `{run_id,html_url,workflow,ref,head_sha,note?}`: only with the hub's decision (the registration's answer names one of its tags, else `upstream_error`, `decision_missing`, nothing started);
    the branch's tip must still be the checked head (`rights_denied` otherwise; a run GitHub names is read back, and one of another head is cancelled and `rights_denied`);
    `POST /actions/workflows/{workflow}/dispatches` with `ref` as `refs/heads/<ref>` (never a bare name, which GitHub may resolve to a tag), `inputs` and `return_run_details: true`; `run_id` and `html_url` are the run GitHub names, without them (`204`) `run_id` is `null` with `note` and `html_url` the workflow's page; GitHub's `403` without an access step, `409` and `422` ⇒ `rights_denied`.
    A run whose head GitHub does not name yet at the one read is not cancelled: `run_id` and `html_url` are that run's, with `note` `UNCONFIRMED`, and only the read of the tip held the head (ADR-1259 amendment of 2026-12-23).
    The run's status and conclusion: `github.get_job_logs` with `run_id`, or `github.get_checks` with `head_sha`
- Type: `github.merge_base`
  - Params: `{repo,number,discard?,github_identity?}`
  - Formal checks (runner): allow-list (when set); number ≥ 1; the head branch not protected (`branch_protected`, pre-check) (KOR-48)
  - Dedupe fields: –
  - Window: –
  - Result: `{repo,number,branch,base,head_sha,base_sha,merge_base_sha,up_to_date,conflicts:[{path,kind}],conflicts_total,dir,files,bytes}`: pre-check: write access; the pull request open with its head in the same repository or on the task's own branch of the fork its writes go to (a head the task created, as for `github.rebase`;
    the merge commit and the push then go to that fork branch), else `merge_unsupported`; the base **tip** from its ref, the merge base from compare; `up_to_date` when the merge base is the tip (nothing else happens); the workspace directory must equal the head's tree or what the runner last put into or read from it (build artefacts the compared tree does not track left out, tracked ones count;
    HOT-43), else `workspace_dirty` (`discard: true` replaces it on purpose; where the directory holds git's modes a file whose mode alone differs from the head's is a change as well, HOT-62).
    Executor: the three-way merge of the trees (merge base, head, base tip; Trees API; contents first from the pre-check's export of the workspace, then - while more than a few are missing - from the base's and the head's archives, downloaded once per commit and kept, HOT-52, checked against their blob SHAs,
    single blobs otherwise) imported into `repos/<owner>/<name>` like `github.checkout` (a merged `100755` file keeps its execute bit); everything before the import within 10 minutes, else `timeout` (the workspace unchanged, the session calls it again; a started import is never cut off, HOT-43);
    text conflicts in the diff3 style with the common ancestor (`content`), conflicts without markers `binary`, `modify_delete`, `type`, `mode`, `protected`; the preparation is stored on the device for the merge commit (ADR-084 §4); conflicts listed up to 1000
- Type: `github.list_reviews`
  - Params: `{repo,number,github_identity?}`
  - Formal checks (runner): allow-list (when set); number ≥ 1 (KOR-51, ADR-094 §4)
  - Dedupe fields: –
  - Window: –
  - Result: `{number,head_sha,reviews:[{id,author,state,commit_id,submitted_at,body}],verdicts:[{verdict_id,session_id,profile,outcome,head_sha,created_at}],truncated}`: GitHub's reviews (the newest 100) and the `review.verdict`s this device knows for the pull request within the session's reach (the newest 1000)
    - The verdicts also hold every verdict of the session's task for the pull request from another device of its workgroup (`results.task_verdicts`, ADR-1417 addendum of 2026-12-21), each once, oldest first.
    - `truncated` is also true when those verdicts could not all be read: the hub did not answer, or a verdict it registered did not open.
- Type: `github.get_checks`
  - Params: `{repo,ref,github_identity?,wait_seconds?}` (`wait_seconds` 0-1800, ADR-798 addendum 1)
  - Formal checks (runner): allow-list (when set); `ref` syntax (KOR-51)
  - Dedupe fields: –
  - Window: –
  - Result: `{sha,state:"success"|"failure"|"pending"|"none",check_runs:[{name,status,conclusion}],statuses:[{context,state}],truncated,waited_seconds?,wait_ended?}` (with `wait_seconds`:
    the operation waits while the state is `pending` for an event of GitHub's webhooks on the commit's checks - the commit the last read named - or the fallback time, and answers `wait_ended` `finished`, `no_checks` (still no check after the fallback time;
    a commit without checks yet is waited for), `timed_out` or `restart`): `failure` when a finished run (conclusion other than `success`, `neutral`, `skipped`) or a status (`failure`, `error`) failed, else `pending` while one is not finished, `none` without any; every page of the check runs is read (up to 1000;
    a commit with more is refused as an invalid GitHub answer instead of judged on a part, ADR-692)
- Type: `review.verdict`
  - Params: `{repo,number,head_sha,outcome:"passed"|"rejected",summary,evidence?:[{kind:"operation"|"test_run"|"security_report"|"url"|"note",ref}],record?:{run,passes,models,findings:[{class,harm?,reopens?}]}}`
  - Formal checks (runner): summary 1–4000, evidence ≤ 50 (ref 1–1000); with `separate_duties` a session that made, pushed or rebased `head_sha` is `rights_denied` (KOR-51, ADR-094 §§4, 6); no GitHub request; target of ADR-538 §4a, rule E-62, last steps of P7: the guest seals `summary` and `evidence` under the session key and the party open decision D-538-3 names checks and writes them
  - Formal checks of `record` (runner, `contracts/ops/objects.json#/$defs/review_record`, pull request records):
    - `run` 1 or 2, `passes` 1–5, `models` 1–8 model IDs (one per lane, in lane order), `findings` at most 100.
    - Each finding has `class` of the closed list `merge_blocker`, `task_todo`, `hint`, and no key but `class`, `harm` and `reopens`.
    - `harm` is of the closed list `build`, `regression`, `security`, `data`, `money`, `rule`, `false_rule`; `reopens` is a UUIDv7.
    - The runner names the facts in clear in the registration (`review_record`, only to a hub with `limits.api` 12).
    - The hub decides the rest with the reasons of H3f (section 8.3): more than 50 findings `findings_limit`, a merge blocker without a harm `harm_missing`, and a model ID out of the hub's form `review_facts`.
    - A harm or `reopens` on another class, or the same `reopens` twice, is `finding`; further reasons are `not_core`, `not_kept`, `stale_head`, `not_reviewer` and `review_recorded`.
  - Dedupe fields: repo, number, head_sha, session
  - Window: 30 days
  - Result: `{verdict_id,repo,number,head_sha,outcome,profile,review_record?}`: `profile` = the name of the session's effective rights profile at the verdict (null without); `review_record` only for a verdict with `record` toward a hub that decided it: `{accepted:true}` (the record is stored) or `{refused,message}` (`not_core`, `not_kept`: no record, the review stays a comment)
- Type: `security.report`
  - Params: `{repo,ref,tool,passed,findings:{critical,high,medium,low,info},run_id?,summary?}`
  - Formal checks (runner): `tool` `^[A-Za-z0-9._+-]{1,64}$`; `run_id` a `test.run` of this task (`not_found`) (KOR-51); target of ADR-538 §4a, rule E-62, last steps of P7: the guest seals the report's text and findings under the session key and the party open decision D-538-3 names checks and writes them
  - Dedupe fields: – (idempotency key only)
  - Window: –
  - Result: `{report_id,repo,ref,tool,passed,findings}`
- Type: `github.merge`
  - Params: `{repo,number,head_sha,method?:"merge"|"squash"|"rebase",github_identity?}`
  - Formal checks (runner): allow-list (when set); pre-check and again right before the call: open and no draft (`merge_unsupported`), head = `head_sha` (`merge_outdated`), base not protected by the workgroup (`branch_protected`), the workgroup's `merge_criteria` and `separate_duties` (`rights_denied` with the sentence of the first criterion not met;
    ADR-094 §§5–6), on a base that declares migration series the pull request's migrations against the current tip of the base (`merge_outdated` naming the number to take, also without CI), one merge at a time per repository and base (a wait over two minutes is a retryable `timeout`; a base changed meanwhile `merge_outdated`; ADR-855);
    the pull request's current title and text against the binding rule of its repository (CONTRIBUTING.md "Pull request text" at the base branch, ADR-702 amendment of 2026-12-14;
    only where CONTRIBUTING.md states that rule; also a text edited on GitHub outside the platform), in the pre-check and again right before the merge call:
    `rights_denied` with `comment_rules=<codes>: …` naming each broken part and the fix (`github.update_pull_request`), also each line of a section that is missing, repeated, unanswered or a `none` without its reason (ADR-702 second amendment of 2026-12-14), `upstream_error` when the rule or the changed-file list cannot be read; a release pull request of the release automation is exempt;
    the review rule of ADR-1153 decision 1 and the light-check rule of ADR-1153 decision 10 are, since WP-29c (ADR-1932, amendment of 2026-12-21), no check of the runner: the hub's merge executor judges them on its kept facts of exactly the pinned head and refuses with its reason (ADR-1660);
    Review 1 and a Review 2 without any defect, of the model the hub decided for the base, must both name exactly the merged head (ADR-1153 decision 1; a Review 2 the A38 guard carries over a merge of the base counts for Ready only, never for the merge);
    the one exception is a head the visual baseline carry of ADR-1525 keeps: both reviews name the reviewed head, and an approved visual review by a poster with write access names the merged head;
    the light checks are judged on the newest run of each light check the repository's trusted `.github/pr-guard.json` names, on exactly the head;
    a runner of version 6, or of version 7 before WP-29c (the version is not raised, so the hub cannot tell them apart), still refuses in its pre-check with `review_rule=<code>` or `checks_rule=<code>`, with the Review 2 model of its own policy or of `review2_models` (fail closed)
  - Hub check H3c (ADR-695 addendum of 2026-12-14): the hub refuses a release with `merge_release_base`, because a person merges releases.
    A release is a pull request into `staging` or `main`, or one from `develop`, `staging` or `main` of the same repository into any base.
    The hub decides on `merge_release` of the registration, which the runner measures from the branches its pre-check read against the hub's `limits.release_bases` and `limits.release_heads`.
    A fact that could not be read refuses as well, and a merge without `merge_release` is refused with `runner_outdated`, which a device that did not announce `code.runner_outdated` reads as `rights_denied`.
  - Hub check H3d (ADR-1905, superseding the session refusal of ADR-1433): a `github.merge` is the hub's merge request of the person the session acts for, the task owner.
    The registration names `merge_target` (`{repo, number, head_sha, pull: {epoch, tag}}`, to a hub with `limits.api` 8); one without it is `rejected` with `runner_outdated` (a device that did not announce `code.runner_outdated` reads `rights_denied`).
    An accepted one asks `agent_hub.merging.requests.for_task` for a pull request of the session's own task under the owner's merge grant, with the operation's ID as idempotency key, pins its answer (`hub.merge_operation`) and answers it as `merge_request`.
    That is the request, or `{error, reason?}`: `not_found`, `rights_denied` with `no_grant`, `release_pull`, `opt_out` or `switch_off`, `merge_outdated` with `not_open`, `base_mismatch`, `stale_head`, `frozen` or `duplicate`.
    A repetition of the registration answers the pinned answer and asks nothing; one with another target is `409 id_conflict`.
    The rights profile still decides (H2b): a profile without the class `merge` is denied.
  - Dedupe fields: repo, number, head_sha
  - Window: 24 h
  - Result: `{requested:true,request_id,number,base,head_sha,state,reason,merge_sha}` (`result_github_merge_requested`): the device's executor returns the hub's answer and calls no GitHub; the hub's executor merges exactly the pinned head after it revalidated everything (ADR-1660 section 4); a refusal fails the operation with the hub's code and sentence.
    A guest of an older golden gets the request as a failed answer (`upstream_error`) that names it; `{merged:true,sha,number}` is the form of the merges a device carried out before ADR-1905.
- Type: `task.set_title`
  - Params: `{title}`
  - Formal checks (runner): 1–120 chars, single line
  - Dedupe fields: –
  - Window: –
  - Result: `{}` (runner writes a device-authored `task.meta` event; target of ADR-538 §4a, rule E-62, last steps of P7: the guest seals the text under the session key and the party open decision D-538-3 names writes the event)
- Type: `task.complete`
  - Params: `{result}`
  - Formal checks (runner): 1–280 chars, single line (the result in one sentence, sealed in `operation.params`); main sessions only (a subagent ⇒ `denied`, `rights_denied`) (HOT-53, ADR-387 §3)
  - Dedupe fields: – (idempotency key only)
  - Window: –
  - Result: `{}` – succeeds at once; the hub books the task as completed at the end of the turn (`task.close {by: "agent", reason: "agent_done", operation}`, `completed_by` `agent`) when no pull request of it is open, no prompt waits for delivery, its attention record is `done/idle`,
    no question or approval came after the newest prompt and no task it captured with `person.request` is open and no pull request it created lacks its link (only a report of the turn that just ended counts; `attention.recheck` books a waiting report once nothing is open)
  - Changed by ADR-076 addendum 2026-12-14: the newest input of a person ends a question here as in the attention record, the newer of the newest prompt and the newest turn a person typed into the pane of a main session (`agent_hub.attention.store.person_input`).
- Type: `task.mode`
  - Params: `{mode,on,quote?}`
  - Formal checks (runner): `mode` a mode name; `on: true` needs `quote` (3–1000 chars), a part of the acting person's verified instruction of the turn (white space and case folded; a turn of typed text has none, ADR-636) – else `mode_not_instructed` (pre-check, KOR-75, ADR-098 §3; 18-working-modes.md §3)
  - Dedupe fields: – (idempotency key only)
  - Window: –
  - Result: `{mode,on}`; the runner reports the outcome with `PUT /v1/device/tasks/{task}/modes/{mode}` (`404` ⇒ `not_found`, `403` ⇒ `rights_denied`, `409 mode_needs` ⇒ `mode_needs`)
- Type: `human.question`
  - Params: `{question,reason?}`
  - Formal checks (runner): 1–4000 chars; `reason` a reason name; main sessions only (a subagent ⇒ `denied`, `rights_denied`) (KOR-39, ADR-076 §3)
  - Question rule (ADR-2194, the switch `work_through`): while the device state names `question_rule` (§6.1), a main session of a guest with the change `WORK-THROUGH` whose start carried the rule must name in `reason` one of its reasons - `sign_in` (a login, captcha or second factor),
    `missing_access` (a missing right, connection or secret), `reserved_approval` (an approval the rules reserve for a person, such as production), `order_conflict` (a contradiction to an explicit order of the person or a change of its decided core) -, else the pre-check refuses it with
    `question_needs_reason` and the sentence that tells the session to evaluate the existing solutions, decide by the principle "consistent with what exists, and professional", record the decision with its reason and go on; registered `rejected` like every local refusal.
    Without the rule a `reason` is not checked, but it is not dropped: it travels with the operation, the situation view shows it with the question, and the task a `person.request` captures ends its description with it ("not checked" is never "not displayed or conveyed").
    The runner reads whether the start the session's guest accepted handed it the rule from its own store (`runner.session_question_rule`), also after a restart of the daemon, so a question the guest passed on from `AskUserQuestion` is never refused, except in the cases the next sentences name.
    Since #2335 the runner keeps every start as an attempt with the rule it handed and the form of acknowledgement its guest gives (`runner.session_question_attempt`, `ack_form` `attempt`, `rule` or `none`), and it records only the rule it stored with the attempt the guest acknowledges in that form.
    A guest with the change `WORK-THROUGH-HANDOVER` that received `question_attempt` names it in its `sandbox_ready` record together with `question_rule`; the runner then takes the stored rule of exactly that attempt, never the one `question_rule` names, and only for an attempt of the form `attempt`.
    A record that names `question_rule` alone (`WORK-THROUGH-ACCEPTED`, #2310) counts only for the newest outstanding attempt of the form `rule` that handed exactly that rule, and a record that names neither field counts only while the newest outstanding attempt is of the form `none`.
    The guest and the pre-check agree about every start the runner recorded an attempt for and the guest acknowledged in the form that attempt expects.
    An acknowledgement that matches no outstanding attempt in that form - also one that names neither field while no attempt of a guest that names neither is the newest outstanding one - changes nothing and is logged (`runner.rules question_ack_unmatched`).
    The one remaining exception is a guest with `WORK-THROUGH` alone after a retried start that changed the rule, until the next start (ADR-2194, question gate decision 6).
    After an unmatched acknowledgement, for example for a start an older runner prepared, the previous record stays until the next start: with a rule it refuses every question the guest passes on, without one (or without a record) the session is unchecked until then.
    The tool `AskUserQuestion` carries no reason: while the start held the rule the guest denies it (rule 2, `question_needs_reason` of `contracts/mcp/hook-deny-reasons.json`) and requests no `human.question`.
  - Dedupe fields: –
  - Window: –
  - Result: `{}` – succeeds at once; the task waits for a person (`needs_decision/question`) until the next prompt answers it
- Type: `human.approval`
  - Params: `{question,reason?}`
  - Formal checks (runner): as `human.question`, also the question rule
  - Dedupe fields: –
  - Window: –
  - Result: `{}` – as `human.question`, the view offers approve / decline (`needs_decision/approval`); the answer prompt starts with `Approved.` or `Declined.`
- Type: `person.request`
  - Params: `{person,title,text,urgency?,reason?}`
  - Formal checks (runner): `person` a user ID, title 1–120 chars single line, text 1–4000 chars, `reason` a reason name; main sessions only (as `human.question`), and the question rule of `human.question` (ADR-2194 decision 3: `person.request` follows the same list); the registration carries
    `person_request` `{task_id,assignee_id,urgency?,meta_event}` (the task's `task.meta` sealed by the device);
    the hub refuses `params_invalid` without it, for the task owner (the session asks as the agent of its task, ADR-636) or for anybody who is no active member or does not read the workgroup (ADR-351)
  - Dedupe fields: –
  - Window: –
  - Result: `{task_id}` – the hub captured the task for the person when it accepted (`request_task_id`), owned by the task owner; the person is notified, each answer on its whiteboard and its close ping the session (`whiteboard.entry`, level `task`, `ref` = entry or task)
- Type: `mail.find` (KOR-74, ADR-099 §4)
  - Params: `{mailbox, from?, subject?, since?, until?, folder?, limit?, body?, id?, wait_seconds?}`
  - Formal checks (runner): `mailbox` the name or ID of a mailbox released to the session's workgroup; `from`/`subject` 1–200 printable ASCII without `"` and `\`; `folder` `inbox`/`spam`/`all` (default); `limit` 1–20 (5); `id` `<folder>:<uid>`; `wait_seconds` 0–300 (0)
  - Dedupe fields: –
  - Window: –
  - Result: `{mailbox:{id,name,email}, messages:[{id,folder,from,to,subject,date,size,text?,links?,text_truncated?}], waited_seconds, timed_out}` – executed by the device over IMAP without a VM; waits for a matching mail that arrived at or after `since` (default two minutes before the request); `not_found` names the released mailboxes; read only
- Type: `mail.draft` (ADR-904 S2a)
  - Params: `{mailbox, to?, cc?, bcc?, subject?, body?}`
  - Formal checks (runner): `mailbox` as `mail.find`; addresses without display name, at most 50 together in `to`, `cc`, `bcc`, each list without repeats; `subject` one line of at most 998 characters without a character that ends a line (C0 controls, DEL, U+0085, U+2028, U+2029; a mail header refuses them);
    addresses at most 254 characters, each an addr-spec whose local part is a dot-atom without `=?` (no RFC 2047 encoded word, which a header parser would decode into other addresses), headers built from the addr-specs, never parsed from text; `body` plain text of at most 65 536 characters; subject and body only text UTF-8 can encode (no lone surrogate;
    the runner's formal checks, `params_invalid` naming the field); no attachments → `{mailbox, message_id, drafted}`: the draft in the drafts folder (`\Draft`); class `write`, no dedupe
- Type: `mail.send` (ADR-904 S2a, decision 8)
  - Params: `{mailbox, to, cc?, bcc?, subject, body}`
  - Formal checks (runner): as `mail.draft`, `to` at least one address → `{mailbox, message_id, recipients, refused, sent_copy}`: sent over the mailbox's SMTP server as its owner (`Bcc` never in the sent mail), a copy in the sent folder unless the server keeps one; held while the owner's confirmation is asked (`POST /v1/device/mailboxes/{id}/write-use`);
    class `write`, no dedupe (an idempotency key); a failure after the request left is never retried
- Type: `mail.label` (ADR-904 S2a)
  - Params: `{mailbox, id, add?, remove?, move?}`
  - Formal checks (runner): `id` a mail of a `mail.find` answer; `add`/`remove` at most 10 of `seen`, `flagged`, `answered` or a keyword `^\$?[A-Za-z0-9_-]{1,63}$`; `move` `inbox`/`spam`/`archive`/`trash`; at least one of the three → `{mailbox, id, moved_to}`; class `write`
- Type: `dfx.debug` (DBG-01, ADR-110 §4)
  - Params: `{table, select, where?, groupBy?, orderBy?, limit, offset?}`
  - Formal checks (runner): the DTO of the DFX API's `POST /support/debug`: `table` `^[a-z_][a-z0-9_]{0,63}$`; `select` 1–100 items (`column`, `jsonb` with `jsonbPath`, `aggregate`); `where` a tree of `leaf`/`and`/`or`/`not` (depth ≤ 5, ≤ 50 leaves); `groupBy`/`orderBy` ≤ 20; `limit` 1–10000; `offset` 0–1000000;
    every turn of a task of the owner of the `dfx_debug` sign-in released to the session's workgroup, whoever instructs it (ADR-636, E-72 point 3A)
  - Dedupe fields: –
  - Window: –
  - Result: `{table, keys, rows, rows_total, truncated}` – executed by the device without a VM, read only (no `poll`); refusals of the endpoint as `params_invalid`, `limit_exceeded`, `upstream_error`
- Type: `cloudflare.pages_deploy` (CFP-01, ADR-524 §4)
  - Params: `{project, branch, commit_hash, commit_message, dir, functions?, digest?, smoke_path?}`
  - Formal checks (runner): `project` a Pages project name on the token owner's list; `branch` `^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$`; `commit_hash` 40 hex; `commit_message` 1–2000 chars; `dir`, `functions` relative paths below `/workspace` of the session's work VM (no `.`, `..` or `.git` segment), `smoke_path` a file of `dir`, relative to it; `digest` 64 hex;
    every turn of a task of the owner (ADR-636), with the owner's `cloudflare_pages` token released to the session's workgroup; class `merge`
  - Dedupe fields: – (idempotency key only)
  - Window: –
  - Result: `{project, branch, environment, deployment_id, url, address, previous_deployment_id, files, uploaded, bytes, digest, functions, smoke:{url, ok, status, attempts, probe, matched}}` – the device packs `dir` (and `functions`, the output of `wrangler pages functions build --outfile`) from the VM, refuses incomplete packs and wrangler configurations (`params_invalid`),
    uploads with Cloudflare's Direct Upload, waits for the stage `deploy` and smoke-tests the real address; retryable only before the create request left the device (or when its connection was never made, or for a `429`);
    a lost answer, a successful answer without a readable deployment and a runner that stopped during the operation (`timeout`, not retryable) say to check the project's deployments first
- Type: `cloudflare.pages_rollback` (CFP-01, ADR-524 §5)
  - Params: `{project, deployment_id}`
  - Formal checks (runner): `project` as above; `deployment_id` a Cloudflare deployment ID; the same access as the deploy; class `merge`
  - Dedupe fields: – (idempotency key only)
  - Window: –
  - Result: `{project, deployment_id, previous_deployment_id, url, address, smoke}` – `POST …/deployments/{id}/rollback`; an unknown deployment ⇒ `not_found`; retryable by the same rule as the deploy, for the rollback request
- Type: `loki.query` (LOKI-01, ADR-775 §4)
  - Params: `{query, since_minutes?, start?, end?, limit?, direction?, step?}`
  - Formal checks (runner): `query` LogQL, printable ASCII 1–2048; either `since_minutes` 1–1440 (default 60) or `start` and `end` (UTC times, `end` ≤ now + 60 s and after `start`, at most 24 h apart, `start` at most 30 days ago); `limit` 1–1000 (default 100); `direction` `backward` (default) or `forward`; `step` 1–3600 s;
    only in a session that, with every running session of its task, runs on an own access of a permitted provider family (the first or the second agent program's, ADR-775 section 3 as amended on 2026-12-23); the workgroup released for production logs
  - Dedupe fields: –
  - Window: –
  - Result: `{result_type, entries, series, rows_total, truncated}` – run by the hub with its own login (`POST /v1/device/loki/query`), read only (one `GET` of `/loki/api/v1/query_range`); refusals as `rights_denied`, `limit_exceeded`, `params_invalid`, `upstream_error`, `timeout`; `hub_unreachable` while the device cannot reach the hub
- Type: `monitor.set_check` (ADR-940 §2, P2)
  - Params: `{path, interpreter?}`
  - Formal checks (runner): `path` a relative path of the session's workspace (no empty, `.` or `..` segment, at most 1024 characters), a regular file of 1 byte to 256 KiB; `interpreter` `python3` (default), `node` or `bash`; class `write`
  - Dedupe fields: – (idempotency key only)
  - Window: –
  - Result: `{version, size, sha256}` – the guest reads the file (`POST /v1/sessions/{id}/monitor/check`), the device seals it with the key salt of version 1 (a new one for the first) under the workgroup key (04-crypto.md §4.11d) and stores it (`PUT /v1/device/tasks/{task}/monitor/check`; `409 check_exists` retried); `409 monitor_off` ⇒ `not_found`
- Type: `monitor.result` (ADR-940 §8, P2)
  - Params: `{run_id}`
  - Formal checks (runner): a run of the session's own task; class `read`
  - Dedupe fields: –
  - Window: –
  - Result: `{run_id, outcome, error_code, hits, note}` – `GET .../monitor/runs/{run}/sealed`, the result opened on the device (`404` ⇒ `not_found`)
- Type: `monitor.mute` (ADR-940 §4, P2)
  - Params: `{key, hours?, ack?}`
  - Formal checks (runner): `key` 1–200 characters, `hours` 1–8760 (absent: until the hit clears), `ack` acknowledges (with no `hours`: only that); class `write`
  - Dedupe fields: –
  - Window: –
  - Result: `{acked, muted_until}` – the key's digest under the check's salt (`PUT .../monitor/mutes/{digest}`; no check yet or a digest never reported ⇒ `not_found`)
- Type: `monitor.configure` (ADR-940 §3, P2)
  - Params: `{interval_s}`
  - Formal checks (runner): 60–86400; class `write`
  - Dedupe fields: –
  - Window: –
  - Result: `{interval_s}` – `PUT .../monitor/interval`; never a brake
- Type: `web.request` (ADR-904 S1b, ADR-101 decision 2)
  - Params: `{item, url, method?, place?, headers?, body?, timeout_seconds?}`
  - Formal checks (runner): `item` the ID of an agent vault item (kind `api_key` or `login`) whose policy names the session's workgroup, task and the tool `web_request`; `url` `https`, a host name or IPv4 address, no user part or fragment, at most 2048 characters, on the origin the item's `url` field names; `method` `GET` (default), `HEAD`, `POST`, `PUT`, `PATCH`, `DELETE`;
    `place` a choice among the places the item's owner named: `header` or `query` (`api_key`: the item's `header` field with its `prefix`, default `Bearer ` for `Authorization`, and its `query` field; `Authorization: Bearer` when it names neither) or `basic` (`login`, its only place); `headers` at most 20 (no host, framing, `Accept-Encoding` or hop-by-hop header, each once);
    `body` text up to 65536 characters (not with `GET`/`HEAD`); `timeout_seconds` 1–60 (default 30); class `write`
  - Dedupe fields: – (idempotency key only)
  - Window: –
  - Result: `{status, headers, body, body_bytes, truncated, masked}` – executed by the device rule E-62 names (a credential type of the central routing, 4.16a;
    for a session on a platform device the central executor, never the runner device - while none serves the workgroup the hub refuses the item, `rights_denied`), never in the session or a work VM:
    the item through `POST /v1/device/vault/items/{id}/use` (tool `web_request`, audit `vault.use`), opened in memory, one request to a public address of the host (no redirect followed, `Accept-Encoding: identity`, at most 1 MiB received, body within 200 KiB), every form of the secret replaced by `[hidden]`; any HTTP status is a result; refusals as `rights_denied`, `not_found`, `params_invalid`;
    `timeout`/`upstream_error` retried only for `GET`/`HEAD`; audit `vault.web_request`
- Type: `host.exec` (ADR-904 §4, stage S4a)
  - Params: `{command, cwd?, timeout_seconds?, stdin?, wait_seconds?}`
  - Formal checks (runner): `command` 1–8192 characters without NUL; `cwd` an absolute path or one that starts with `~/` (default `~/`), at most 1024 characters without control characters; `timeout_seconds` 1–600 (default 60); `stdin` at most 65536 characters; `wait_seconds` 0–300 (default 0); class `run`;
    only for the owner's own task in a workgroup the owner released the bridge to, of the owner's private organization where the owner alone writes, on an own device of that organization (the hub decides, `POST /v1/device/host/request`)
  - Dedupe fields: – (idempotency key only)
  - Window: –
  - Result: `{exit_code, stdout, stderr, stdout_bytes, stderr_bytes, truncated, timed_out, duration_ms}` – run by the owner's laptop bridge (`agent-platform host on`) as `/bin/sh -c` in the owner's account, never on the device or in a VM: after the owner's confirmation on the laptop (on by default) or within a standing permission of the task for `shell`;
    each stream within its first 64 KiB (`truncated`), `exit_code` null after the timeout (`timed_out`) or a signal; the bridge refuses the known credential tools (`rights_denied`, best effort); a bridge not connected ⇒ `host_offline` at once (with `wait_seconds` it waits that long), never queued; the owner's deny ⇒ `rights_denied`; no answer in time ⇒ `timeout`; audit `host.use` without content
- Type: `host.file` (ADR-904 §4, stage S4a)
  - Params: `{action, path, content?, encoding?, wait_seconds?}`
  - Formal checks (runner): `action` `read`/`write`; `path` as `cwd` of `host.exec`; `content` only with `write` and required there (`params_invalid`), at most 174764 characters; `encoding` `utf8` (default) or `base64`; `wait_seconds` as for `host.exec`; class `run`; the same access as `host.exec`
  - Dedupe fields: – (idempotency key only)
  - Window: –
  - Result: `{action, path, bytes, content?, encoding?}` – read (at most 128 KiB, `too_large` ⇒ `size_exceeded`) or write (create or replace one file of at most 128 KiB, not its directory) in the owner's account by the laptop bridge, after the owner's confirmation or within a standing permission for `files`; the credential stores of the home directory are refused (`rights_denied`, best effort);
    a missing file or directory ⇒ `not_found`, no permission ⇒ `rights_denied`; otherwise as `host.exec`
- Type: `host.applescript` (ADR-904 §4, stage S4b)
  - Params: `{script, timeout_seconds?, wait_seconds?}`
  - Formal checks (runner): `script` 1–8192 characters without NUL; `timeout_seconds` and `wait_seconds` as for `host.exec`; class `run`; the same access as `host.exec`
  - Dedupe fields: – (idempotency key only)
  - Window: –
  - Result: the result of `host.exec` – the laptop bridge runs the script with `osascript` from its standard input in the owner's home, after the owner's confirmation (the question shows the whole script, line by line, every invisible character written out) or within a standing permission for `applescript`;
    a script that names the keychain, the Security framework, a hardware security key or a credential tool of `host.exec` is refused (`rights_denied`, best effort, decisions 6 and 4); a computer without `osascript` ⇒ `upstream_error`; otherwise as `host.exec`
- Type: `host.browser.navigate` (ADR-904 §4, stage S4b)
  - Params: `{url, wait_until?, snapshot?, wait_seconds?}`
  - Formal checks (runner): `url` http(s) without spaces or control characters, at most 4096; `wait_until` `load` (default) or `domcontentloaded`; `snapshot` (default true); `wait_seconds` as for `host.exec`; class `run`; the same access as `host.exec`
  - Dedupe fields: – (idempotency key only)
  - Window: –
  - Result: the page after it (`result_host_browser`, below at `host.browser.screenshot`); a page that did not open ⇒ `ok: false`
- Type: `host.browser.snapshot` (ADR-904 §4, stage S4b)
  - Params: `{wait_seconds?}`
  - Formal checks (runner): as `host.browser.navigate`
  - Dedupe fields: – (idempotency key only)
  - Window: –
  - Result: the page of the bridge's tab with its snapshot
- Type: `host.browser.click` (ADR-904 §4, stage S4b)
  - Params: `{target, snapshot?, wait_seconds?}`
  - Formal checks (runner): `target` a ref of the last snapshot (`e12`) or a CSS selector, 1–256 characters without control characters; otherwise as `host.browser.navigate`
  - Dedupe fields: – (idempotency key only)
  - Window: –
  - Result: the page after a left click in the middle of the target; no such element ⇒ `ok: false`
- Type: `host.browser.type` (ADR-904 §4, stage S4b)
  - Params: `{target, text, clear?, submit?, snapshot?, wait_seconds?}`
  - Formal checks (runner): `target` as for `host.browser.click`; `text` 1–2000 characters without NUL; `clear` (default true) replaces the element's content, `submit` (default false) presses Enter; otherwise as `host.browser.navigate`
  - Dedupe fields: – (idempotency key only)
  - Window: –
  - Result: the page after the text was inserted into the focused target
- Type: `host.browser.evaluate` (ADR-904 §4, stage S4b)
  - Params: `{expression, snapshot?, wait_seconds?}`
  - Formal checks (runner): `expression` 1–8192 characters without NUL; otherwise as `host.browser.navigate`
  - Dedupe fields: – (idempotency key only)
  - Window: –
  - Result: the page with `value`, the JSON text of the expression's value (at most 24000 characters, `truncated`); a throw ⇒ `ok: false` with its message
- Type: `host.browser.screenshot` (ADR-904 §4, stage S4b)
  - Params: `{full_page?, snapshot?, wait_seconds?}`
  - Formal checks (runner): `full_page` (default false), `snapshot` (default false); otherwise as `host.browser.navigate`
  - Dedupe fields: – (idempotency key only)
  - Window: –
  - Result: `{ok, error?, url, title, snapshot, truncated, value?, image?}` (`result_host_browser`, the result of every `host.browser.*`) – the same tool shape as the platform browser:
    the laptop bridge drives a tab of its own in the owner's signed-in Chrome through the developer protocol the owner opened on the laptop's loopback (never another address), after the owner's confirmation (every parameter and the whole expression shown) or within a standing permission for `browser`;
    the page after the action, a failed action as `ok: false` with `error` (no element of that target, a page that did not open, an expression that threw, a picture too large); `snapshot` at most 60000 characters (a password field never shows its value), `value` the JSON text of an evaluated value (at most 24000), `image` `{format: png|jpeg, data}` (base64, at most 160000 characters);
    the bridge reads no cookie or password store, `evaluate` reads what the page's own script reads; no developer connection open ⇒ `upstream_error` (`no_browser`); otherwise as `host.exec`
- Type: `telegram.find` (ADR-904 S2b, row 2e)
  - Params: `{item, chat?, query?, before_id?, limit?}`
  - Formal checks (runner): `item` the ID of a vault item of kind `telegram_account` whose policy allows the tool `telegram` for the task; `chat` `me`, `@username` or a chat's ID (`^(me|@[A-Za-z][A-Za-z0-9_]{3,31}|-?[1-9][0-9]{0,19})$`); `query` 1-200 characters without a control character and `before_id` 1-2147483647 only with `chat`; `limit` 1-50 (20)
  - Dedupe fields: -
  - Window: -
  - Result: `{chat, chats, messages, truncated}` - without `chat` the newest dialogs of the owner's account (`chats`), with `chat` its newest messages (`messages`: `id`, `date`, `out`, `from_id`, `text` cut to 4096, `media`, `reply_to`), older than `before_id`, containing `query`; executed by the central executor with the account from the vault (MTProto), never seen by the session; class `read`
- Type: `telegram.send` (ADR-904 S2b, row 2d, decision 8)
  - Params: `{item, chat, text, reply_to?}`
  - Formal checks (runner): `item` and `chat` as `telegram.find`; `text` 1 to 4096 UTF-16 code units without a lone surrogate (`params_invalid`); `reply_to` a message ID
  - Dedupe fields: - (idempotency key only)
  - Window: -
  - Result: `{chat, message_id, date}` - one plain-text message as the owner (no formatting, no link preview, no media); a personal account only in the owner's own tasks where the owner alone writes (decision 13); held while the owner's confirmation is asked; at most ten new sends a minute per item (`limit_exceeded`);
    a failure after the request left is never retried, nor a send found running after a restart; class `write`
- Type: `milestone.list` / `milestone.show` (ADR-1049 §8; feature `milestones`)
  - Params: `{state?}` / `{milestone_id}`
  - Formal checks (runner): `state` `open` (default) or `ended`; class `read`; the registration carries `milestone_query {state?}` / `{milestone_id}`
  - Dedupe fields: –
  - Window: –
  - Result: `{milestones:[{id, wg_id, due_at, target, state, reasons, figures, linked}]}` (at most 50 the task owner reads; `linked`: the task or one of its link rows is in it) / `{milestone, prs:[{id, task_id, state, own}], items:[{id, position, done}], hidden}`; the hub answers when it accepts the registration; an unknown or unreadable milestone ⇒ `not_found`; titles and goals stay sealed;
    while the feature is off ⇒ `unknown_type`
- Type: `milestone.link_pr` / `milestone.link_task` (ADR-1049 §8; feature `milestones`)
  - Params: `{milestone_id, repo, number}` / `{milestone_id}`
  - Formal checks (runner): `repo` and `number` as `github.get_pull_request`; class `write`; the registration carries `milestone_link {milestone_id, epoch, tag}` (the tag of the task's link row under the workgroup's current key) / `{milestone_id}`
  - Dedupe fields: –
  - Window: –
  - Result: `{milestone_id, link_id, created, state}` – only a link row of the session's own task, only the own task, as the task owner (a contributor of the milestone);
    no such link row ⇒ `params_invalid` (`pr_not_linked`), a reached or cancelled milestone ⇒ `params_invalid` (`milestone_ended`), another workgroup ⇒ `params_invalid` (`other_workgroup`), no right ⇒ `rights_denied`, a bound ⇒ `limit_exceeded`; the same live link ⇒ `created: false`
- Type: `task.todo_list` / `task.todo_add` (pull-request-records.md "The to-do list of a task"; feature `task_todos`)
  - Params: `{after?}` / `{text}`
  - Formal checks (runner): `after` 0–2147483647; `text` 1–300; class `read` / `ask` (every session of the task, a review too); the registration carries `task_todo {after?}` / `{}` - the text stays sealed and the to-do's ID is the operation's ID
  - Dedupe fields: –
  - Window: –
  - Result: `{todos, next_after, open_todos}` (as `GET /v1/tasks/{task}/todos`) / `{todo, open_todos}`; only the session's own task; the hub answers when it accepts the registration, a repetition answers the to-do as it stands; 200 open to-dos ⇒ `limit_exceeded`; while the feature is off ⇒ `unknown_type`
  - Repetition (`task.todo_list`, `task.todo_add`, `task.todo_done`): the hub keeps the SHA-256 of the first accepted registration's `task_todo` in its audit row `operation.accepted` (`task_todo`), never the field itself.
    A repeated field that does not fit its type ⇒ `400 params_invalid` with the pointer `/task_todo`; a different or missing field ⇒ `409 id_conflict`; registrations accepted before the digest existed keep the check by the facts.
    The work runs before that row, which also keeps whether this operation's work was refused (`task_todo_refused`), so a repetition answers what its own operation did, never another operation's success.
    An unchanged `task.todo_done` whose work was done answers the to-do as it stands now; else the refusal the facts give now, or `todo_state`; one whose work was refused for facts that hold now ⇒ `params_invalid` reason `first_refused` (the to-do stays open).
    An unchanged `task.todo_add` whose work was refused never answers a to-do of its ID: a to-do with that ID ⇒ `params_invalid` `todo_exists`, the task at its limit of open to-dos ⇒ `limit_exceeded` `open_todos_limit`, else `params_invalid` `first_refused`.
- Type: `task.todo_done` / `task.todo_drop` (pull-request-records.md; feature `task_todos`)
  - Params: `{todo_id, repo, number, head_sha}` / `{todo_id}`
  - Formal checks (runner): `repo` and `number` as `github.get_pull_request`, `head_sha` a full SHA; class `write`; the registration carries `task_todo` with the same fields
  - Dedupe fields: –
  - Window: –
  - Result: `{todo, open_todos}`; a to-do of the session's own task done by a pull request at its head (a to-do that is not open ⇒ `params_invalid` `todo_state`);
    the repository is a listed and coordinated core repository of the organization (another repository, also one the hub reads only for the overview ⇒ `not_found` reason `repo`);
    the pull request is the task's own: its `hub.core_pull` row names the task as responsible (otherwise ⇒ `not_found` reason `pull`);
    the head is the one that row keeps (otherwise ⇒ `params_invalid` reason `head`); a to-do of another task or none ⇒ `not_found`;
    `task.todo_drop` is always `denied` `rights_denied`: only a person drops a to-do (`POST /v1/tasks/{task}/todos/{todo}/drop`, `agent-platform todo drop`)
- `task.complete` towards a hub of `limits.api` 10 carries `task_todo {}`; while the feature `task_todos` is on and the task has an open to-do the hub answers `todo {error: params_invalid, reason: open_todos, open_todos}` and the operation fails naming their count (the second condition of a finished task)
- Type: `mac.request` / `mac.release` (ADR-325)
  - Params: `{purpose, duration_minutes?, scope?}` / `{scope?}`
  - Formal checks (runner): purpose 1–500, duration 15–10080 minutes (default 240), scope `task`/`session` (a subagent always `session`)
  - Dedupe fields: –
  - Window: –
  - Result: `{mac_id, state, scope, box, model, chip, cpus, memory_gib, disk_gib, account, until, created, ready_ms}` / `{released, mac_id?}`; without a free box the request waits (`pending`, `mac.state` `waiting`), no box in the stock ⇒ `workvm_unavailable` (17-dedicated-mac.md §2)

GitHub answers of the issue and list types (KOR-25): `401` → `github_not_connected`; `404` → `not_found`; `410`
(issues are disabled in the repository) → `not_found` with the message "Issues are disabled in this repository.";
`403` with the header `x-github-sso: required…` → `upstream_error` with a message that an organisation requires SSO
authorisation of the token (the authorisation URL of the header is never passed on); rate limits as above
(`upstream_error`, `retryable:true`).
There is no new error code.
Texts from GitHub (titles, bodies, comments,
labels, logins) are untrusted data: the session reads them as data, the web renders them only as text and links
only `https:` URLs.

Held operations (KOR-25, ADR-066, `05-runner.md` §12): when the formal check or the pre-check of a `github.*` type
fails with `github_not_connected` (a repository outside a workgroup's list stays `repo_not_allowed` and is rejected at
once), the runner does not reject the operation but holds it for up to
15 minutes and asks the task owner in the task's chat (`session.status` `waiting` with `for_user`, §10, ADR-636);
the MCP call answers
`pending` after its 20 s and the result arrives with `operation.finished`.
After 15 minutes the operation is rejected
with `github_not_connected` ("The task owner did not connect GitHub within 15 minutes.").
At most 3 held operations
per session (more are rejected at once) and at most one `waiting` event per session per 60 s. `github.request_connection` lets a session ask for the connection without another type: held
while the task owner is not connected and the device may receive that connection (a `cred` reader of the owner, or a
certified platform device while the platform key can bring the user's key, ADR-470; judged again on refreshed logs), `identity_unavailable` at once on any other device, else `{login}` at once.
Target of ADR-538 (rule E-62): from step P4 these operations of sessions on platform devices run on a central executor only (§4.16 note).

Held for access (KOR-65, rule E-29, ADR-077): a repository-level pre-check that GitHub refuses for access - `404`, or
a `403` for an organisation's OAuth App restriction, its ban of classic tokens or SAML single sign-on - is held the
same way with `waiting_for:"github_access"` and `next {action, owner, url?}`: `connect` (a GitHub App token while the
OAuth App is set up), `install_app`, `approve_app`, `authorize_sso`, `new_token` or `check_access` (the account itself
has no access); the error message names the same step.
The runner checks the access again every 30 s and at once
when a new credential of the task owner arrives, so the operation goes on by itself once the step is done at GitHub;
after 15 minutes it is rejected with `repo_not_accessible`, the timeout text and the step.
Any other GitHub failure of
a pre-check stays `upstream_error`.

Through the fork (HOT-33): an identity that reads the repository but may not push to it (`permissions.push` false of
`GET /repos/{repo}`, the roles read and triage) is no access refusal and never held.
`github.create_branch`,
`github.commit` and `github.push` go to the identity's fork by themselves: the runner finds it (`GET
/repos/{login}/{name}` when that is a fork of the repository, else the repository's fork list, so another name is
found too) or, when there is none and the repository allows forks (`allow_forking`), creates it at execution (`POST
/repos/{repo}/forks`, after the registration).
Before a branch is created from a branch, the fork's branch of that
name is brought to the repository's state (`POST /repos/{fork}/merge-upstream`; a missing or diverged branch is left
as it is); the new branch starts at the repository's commit.
`github.create_pull_request` opens the pull request from
the fork (`head` = `<fork owner>:<head>`) when the identity may not push and its fork holds the head.
The session
always names the repository; the results of these four types carry `fork` when a fork was used.
When no fork can be
used - the repository does not allow forks and the identity has none, GitHub refuses to create one, or the
connection may not write the fork either - the operation fails at once with `repo_read_only` and a message that names
the account, its rights on the repository and the next step for a person (write access or allowing forks).
An identity that may push to the repository writes there, also after it once wrote through its fork: new branches and
pull requests are in the repository itself.
A pull request from the task's own fork branch is brought up to date on
that branch: `github.merge_base`, `github.commit` with `merge: true` and `github.push` write the merge commit to the
fork; the conflict notice of such a pull request names the same steps (05-runner.md, "The central conflict watch"),
never a rebase.
`repo_not_accessible` stays for a repository the connection does not reach at all.

Compatibility while the parts are rolled out one by one (KOR-25): a type the hub does not know is `rejected` with
`unknown_type` (H3) and a type a guest does not know is forwarded with `local_check:"rejected"` and `unknown_type`;
neither is ever executed in part.
A new type is therefore rolled out hub first, then runners, then goldens: a new
runner beside an old hub would only see its new types refused, an old runner or guest beside a new hub never sends
them.
Old runners never write `session.status` `waiting`; their checks reject as before.
A `github.connect` with `{token}` sent to an
old runner is not understood there (it runs the device flow or fails without `GITHUB_CLIENT_ID`; the token is never
stored), and an old runner answers `{app}` (KOR-65) with `upstream_error`: runners are therefore updated right after the hub.
Web tabs still open with the previous bundle do not know
the new `source`/`scopes` fields and show such a connection as unverifiable until they are reloaded.

Result delivery: the runner writes `operation.result` (encrypted) via the outbox, then the
`operation_transition`, then answers the pending MCP call.
For `duplicate` the runner returns the original
operation's result (decrypted from its `operation.result` event, in the type's result contract: a stored form (§10) has its content empty and `truncated`, `agent_runner.operations.contentfree.answer`) with `status:"duplicate"`.
An original counts only
when it belongs to the same workgroup and carries the duplicate's own dedupe tag (its local row's tag, or `dedupe_tag`
of its `operation.result` event); any other original the hub names is never answered.
If the original is not yet final, the MCP call waits for it within its wait time; otherwise it returns `status:"pending"` with `duplicate_of`, and `get_operation` on the original yields the result later when the original ran on this device.
A result without `dedupe_tag` (written by a runner before this rule) is no original: its duplicates stay `pending` with `duplicate_of` as long as the hub holds the dedupe slot.

## 10. Event bodies (inside the ciphertext)

**Stored forms** (owner decision of 2026-12-12, verbatim: "agent hub soll keine code kopieren speichern, das macht git"; ADR-111 addendum 2026-12-12).
Every event reaches the hub's tables, sealed or not, so no event carries file contents; the session gets the whole result with its answer from the device that ran the operation, which keeps it only in its own store, sealed with the task's key.
Texts a person or a session writes for a reader are no file contents and stay: the bodies of pull requests, issues, comments and reviews, commit messages, the prompts of subagents, the texts of mails, Telegram messages and `person.request`, the queries of `loki.query` and `telegram.find`.
`agent_runner.operations.contentfree` makes the stored forms (`contracts/ops/objects.json` `stored_*`):

- `operation.params`: `host.exec` keeps `command` reduced to the program name (the command's first word, at most 64 characters, only when it is a plain word) - already a first line can be code (`python3 -c`, `echo '...' >> f.py`, `sed -i`, `printf`), so nothing after the program name is kept, and a first word that is no plain word (`[A-Za-z0-9._/+-]`) leaves `command` out - with `command_bytes`,
  `command_sha256` and `command_lines` of the whole command, and `stdin_bytes`/`stdin_sha256` instead of `stdin`; `host.file` `content_bytes`/`content_sha256` instead of `content`; `test.run` and `workvm.request` (the script whose resource declaration sizes the VM) their `command` like `host.exec`; `web.request` `body_bytes`/`body_sha256` instead of `body`;
  `host.applescript` `script_bytes`/`script_sha256` instead of `script`, `host.browser.evaluate` `expression_bytes`/`expression_sha256` instead of `expression` and `host.browser.type` `text_bytes`/`text_sha256` instead of `text` (ADR-904 stage S4b).
  The size limit of the event is checked on the whole parameters.
- `operation.result`: `github.get_pull_request` keeps every file's `path`, `status`, `additions`, `deletions`, never its `patch` (git holds the code: `github.checkout` or `github.bundle` of the head show it again); `github.get_job_logs` keeps the runs and each failed job's steps, conclusion, `log` and `cut` with `excerpt_count` instead of `excerpts`;
  `host.exec` and `host.applescript` the sizes, flags and `stdout_sha256`/`stderr_sha256` instead of the output; `host.browser.*` the page's `ok`, `error`, `url`, `title` and `truncated` with `snapshot_sha256`, `value_sha256` and `image_format`/`image_sha256` instead of the snapshot, the evaluated value and the picture (a result answered from it has an empty snapshot and value,
  no picture and `truncated`); `host.file` a read's `content_sha256` instead of `content`; `web.request` status, headers, `body_bytes` and `body_sha256` instead of `body`; `test.run` its result without `tail`.
- `test.run` and `workvm.run`: no `tail` and no `output` (only `output_bytes`; the run's `log` names only the size of a longer output and where it stays, ADR-080, addendum of 2026-12-12), `command` reduced as above (`""` when the first word is no plain word) with `command_bytes`, `command_sha256` and `command_lines` of the whole command.

A result another device stored reaches a session in its stored form: the original of a duplicate on another device answers without the content (no `test.run` is handed to another device since the ADR-631, addendum of 2026-12-12), every missing content marked (an output or a body empty and `truncated`, a pull
request whose patches were left out `truncated` - the stored form sets it -, a job's excerpts empty and `cut`, a
`host.file` read's content empty while `bytes` keeps its size, a `tail` that says the output stayed on the device that
ran it).
An operation routed to a central executor (§4.16a) would reach its session only through the hub; no runner hands such operations over before step P4 is built (target of ADR-538 §4b, not built).
With that step it would reach its session in two parts: the stored form as the result event, and the whole result sealed to the session's boot key (04-crypto.md §4.15f) through the hub's transfer relay, which keeps it in memory only, or, above 256 KiB, over the archive channel to the central executor.
The executor would keep the whole result only in its own store, sealed to itself, and the git metadata the session's device keeps - whose preparation of a merge holds the literal lines of its conflict markers - would come back sealed to the device's key through the relay, never as fields of the stored form (E-67).
Events written before 2026-12-12 keep their content (E-66); the contracts accept both forms.

- Kind: `org.profile`
  - Body: `{name,description?}`
- Kind: `wg.profile`
  - Body: `{name,description?}`
- Kind: `member.profile`
  - Body: `{display_name}`
- Kind: `device.profile`
  - Body: `{label}`
- Kind: `member.name`
  - Body: `{display_name}`; header `ref` = the user or the invitation the name is for (ADR-073)
- Kind: `topic.profile`
  - Body: `{name}` (1–100 characters on one line); org scope, header `wg=""`, `task=""`, `ref` = the topic ID; written by every member (right `org_member`); the newest event of a `ref` wins; not delivered to devices (KOR-77, ADR-107 §3)
- Kind: `topic.fields`
  - Body: `{fields:[…]}` (at most 50): each `{id,name,type,archived?}` with `type` `integer` (`min?`,`max?`), `single`/`multi` (`options:[{id,label,archived?}]`, at most 50; at most 400 in all fields together, a client rule), `text` (`unique?`), `date` or `bool`; names and labels 1–60 characters on one line; org scope, header `wg=""`, `task=""`, `ref` = the topic ID; right `org_member`;
    the newest event of a `ref` wins, a field or option is archived, never removed; not delivered to devices (ADR-455 §2)
- Kind: `label.profile`
  - Body: `{name,color?,archived?}` (name 1–50 characters on one line; `color` `gray`, `red`, `orange`, `yellow`, `green`, `blue`, `purple` or `pink`); org scope like `topic.profile`, `ref` = the label ID; not delivered to devices (ADR-455 §3)
- Kind: `view.profile`
  - Body: `{name,shared,mode,filters,columns,sort,widths?,titles?,group_by?,collapsed?,deleted?}` (a saved view of the dashboard: name 1–100 characters, `mode` `list`/`table`/`board`, `columns` the column keys `number`, `title`, `status`, `urgency`, `assignee`, `topic`, `github_org`, `github_repo`, `labels`, `workgroup`, `created`, `activity`, `field:<id>`, `sort {column,direction}`,
    `widths` column → pixels, `titles` column → the name the table shows (1–60 characters, at most 100), `group_by` `topic`/`labels`/`status`/`urgency`/`assignee`/`field:<id>`, `collapsed` at most 200 group keys (a status or urgency code, a UUID or `none`);
    `filters` as on the dashboard, also `title` (the title column's filter of an earlier version, 1–200 characters: read as the search only when `search` is not set, ignored beside it; no client writes it any more) and `not_unique` (`true`: tasks whose unique value another task holds); `contracts/events/objects.json#/$defs/body_view_profile`); org scope like `topic.profile`, `ref` = the view ID;
    the newest event of the author of a `ref`'s first event wins; not delivered to devices (ADR-455 §6)
- Kind: `filter.profile`
  - Body: `{name,shared,query,deleted?}` (a saved filter, ADR-906 §6: the text of a query of the query language, at most 4000 characters, under a name of 1–100 characters on one line; `shared` lists it for every member, else for its author only; `deleted: true` in a newer version removes it from the lists, every version stays stored; `contracts/events/objects.json#/$defs/body_filter_profile`);
    org scope like `topic.profile`, `ref` = the filter ID; the newest event of the author of a `ref`'s first event wins; not delivered to devices; the hub takes the kind only while the feature `work_management` is on (`kind_not_allowed` otherwise, and no read names it), stored events stay.
    While the feature `work_management` is off the kind is no kind of the hub (ADR-906 §11): an event of it is refused by rule E3 like one of a kind the hub never had (`400 kind_not_allowed`), and a read that names it in `kinds` is `400 request_invalid`, byte for byte the answer for a kind the hub never had (the hub refuses an unknown kind in `kinds`, it does not ignore it).
    A client therefore names the kind in a read only while `features` of `GET /v1/config` says the feature is on: the web client leaves it out of the kinds of its pull after `resync` otherwise (`web/src/core/work/kinds.ts`, `contracts/vectors/features/kinds.json`), so that pull is answered as before
- Kind: `workflow.profile`
  - Body: `{name,statuses,transitions?}` (the names of a workflow, ADR-906 §1: `name` and every status and transition name 1–60 characters on one line; `statuses` status ID → name, at most 100, `transitions` transition ID → name, at most 400 - the stored statuses and transitions, archived ones included; `contracts/events/objects.json#/$defs/body_workflow_profile`);
    org scope, header `wg=""`, `task=""`, `ref` = the workflow ID; written by an admin (right `org_admin`); the newest event of a `ref` wins; not delivered to devices; the hub takes the kind only while the feature `work_management` is on (`kind_not_allowed` otherwise, and no read names it), stored events stay
- Kind: `resolution.profile`
  - Body: `{name}` (the name of a resolution, 1–60 characters on one line, ADR-906 §1; the built-in resolution has none); like `workflow.profile`, `ref` = the resolution ID
- Kind: `type.profile`
  - Body: `{name}` (the name of an own issue type, 1–60 characters on one line, ADR-906 §2; a built-in type has none, its name is the client's); `ref` = the type ID, org admin
- Kind: `topic.key`
  - Body: `{key, former_keys}` (the key prefix of a topic, an upper-case letter and up to nine upper-case letters or digits, and up to ten former prefixes, which keep old keys resolving, ADR-906 §2); `ref` = the topic ID, org admin; the sealing client checks the form and that no other topic of the organization holds the prefix
- Kind: `subscription.address` (removed, ADR-1892 §6c): the address of a subscription travels sealed in its record's addresses (`PUT /v1/subscriptions/{id}/addresses`); the hub refuses the kind for every write and every read that names it (`400 kind_not_allowed`), and the events stored before stay in `hub.event` (E-66), read by no client
- Kind: `task.meta`
  - Body: `{title,description?,github_org?,github_repo?}` (`github_*`: the task's GitHub organisation and repository `owner/name`, `""` clears; readers take each field from the newest `task.meta` that carries it; KOR-77, ADR-107 §4); header `session=""`, `ref=""`
- Kind: `task.fields`
  - Body: `{values,labels}`: at most 50 values, field ID → integer, string (an option ID, a text of 1–500 characters on one line, a date `YYYY-MM-DD`), at most 50 option IDs or boolean; `labels` at most 20 label IDs; the full set every time, the newest event of a task wins; header like a user's `task.meta` (right `wg_write`); not delivered to devices (ADR-455 §2)
- Kind: `task.agent_name`
  - Body: `{name}` (1–80 characters on one line, or null = automatic name); header `session=""`, `ref=""` (KOR-52, ADR-095 §2)
- Kind: `prompt`
  - Body: `{text,attachments,channel?}`; `attachments` lists at most 10 files attached to the prompt as `{object,name,type,bytes,epoch,salt,digest}` (ATT-01, ADR-109, `04-crypto.md` §4.14; empty for a prompt of text only);
    `channel` (ADR-706) only `"telegram"`: the hosted orchestrator's agent tool wrote the prompt from a text or the transcript of a voice message of a linked Telegram account (ADR-835; absent: the web or a tool); readers honour it only for a prompt of an agent author (the runner's sender line only when the hub reports `via_agent`, §4.6.4;
    the web only when the verified author kind is `agent`) and ignore it on a prompt a person signed; header `session=""`, `ref=""` (prompts address the task)
- Kind: `session.input`
  - Body: `{text}` (1–4096 characters): a text message the starter of a local session wrote in the browser (no keystrokes, KONZEPT E-46); header `task` and `session` set, `ref=""`; author a user (the session's `triggered_by`).
    The local session is removed (ADR-484): `POST /v1/events` refuses the kind and no route takes it; the stored events of ended local sessions stay readable
- Kind: `whiteboard.entry`
  - Body: `{level,text}` (Markdown, ≤ 64 KiB)
- Kind: `whiteboard.edit`
  - Body: `{text,base_event_id}`
- Kind: `whiteboard.delete`
  - Body: `{base_event_id}`
- Kind: `settings.workgroup`
  - Body: `{repositories,protected_branches,pr_draft_default}` (latest wins)
- Kind: `settings.skills`
  - Body: `{source: {repo,ref,manifest} | null}` of the org scope, author an admin; header `ref` = the organization (its skill source) or a workgroup (that workgroup's override), the newest of a `ref` wins (ADR-433 §1)
- Kind: `rules.org` / `rules.workgroup`
  - Body: `{text}`: the rules of the organization (org scope, header `wg`, `task`, `session`, `ref` empty, right org admin) or of the workgroup (wg scope, header `wg` = `scope_id`, `task`, `session`, `ref` empty, right wg write) for every new session there; Markdown of at most 20 000 characters, no NUL, no line that starts with `# Level `; `""` removes them;
    the newest event by `scope_seq` wins (ADR-478 §2)
- Kind: `session.output`
  - Body: journal body of `session.output`
- Kind: `session.tool` / `session.hook` / `session.file` / `session.terminal` / `session.status`
  - Body: journal bodies (§7.2); `session.status` = `{state,reason,details?}` for errors and states, or `{state:"waiting",waiting_for,operation_id,operation_type,repo?,for_user?,until}` while the runner holds an operation of the session for the task owner (§9, KOR-25, HOT-14, ADR-636):
    `waiting_for` `github_connection` (the owner has no usable GitHub connection) or `github_access` (the owner's connection does not reach the repository, KOR-65: with `next {action, owner, url?}`, the one step, `url` built by the runner from its configured GitHub web URL); `for_user` = the task owner (05-runner.md §12 step 3; an older runner named the person who gave the instruction);
    `repo` is left out for types without one; `until` = receipt + 15 min; only platform-checked values, never text of the session; or `{state:"skills",outcome,origin,repo,ref,manifest,sha,skills,error}`: the organization's skill set of one start of the session (ADR-433 §5), loaded with the commit it was pinned to and the names of the skills, or failed with its `skill_error`
- Kind: `operation.params`
  - Body: `{operation_id,type,params,idempotency_key?}`; `params` in the stored form ("Stored forms" above)
- Kind: `operation.result`
  - Body: `{operation_id,status,connection_of?,dedupe_tag?,result?,error?}`; `connection_of` = the user whose own personal connection (GitHub) the executed operation used - the task owner, never anybody else (HOT-14, ADR-070 as amended by ADR-636); `dedupe_tag` = the tag of the operation's dedupe slot (`04-crypto.md` §4.10) when its registration had one (§9 "Result delivery");
    `result` in the stored form ("Stored forms" above)
- Kind: `platform.read`
  - Body: `{tool,arguments,result_count}`
- Kind: `ci.check`
  - Body: `{repo,number,sha,check,state,reason,check_id,job_id,queued_at,started_at,ended_at,duration_ms,exit_code,summary,log}`: one state of one check of a pull request head on the platform's own CI, written by the CI area of the device that runs it whenever the state changes (`held` waiting for Review 1, `queued`, `running`, `passed`, `failed`, `timed_out`, `cancelled`, `error`, `superseded`;
    `reason` a closed code or null; `log` the log reference of the ended check, `{bytes, kept: "nowhere"}`: the complete output goes with the check's VM, the hub stores no full log - ADR-080, addendum of 2026-12-12; an event written before names `{object_id, bytes, stored_bytes, truncated}`, the encrypted log of `04-crypto.md` §4.12 with its `ref` the `job_id`);
    never the command, its environment or a line of output.
    Header `task`, `session` (the session that bears the check), `ref` = the run (one head as the CI controller follows it); right `device_ci_run`: the hub binds a run to the device and task of its first event (`04-crypto.md` §4.3); not delivered to devices (ADR-691)

## 11. Error codes (HTTP status)

400: `request_invalid`, `header_invalid`, `params_invalid`, `non_ascii`, `size_exceeded`, `kind_not_allowed`,
`epoch_stale`, `log_*` (see `04-crypto.md` §8), `invite_code_invalid`, `ceremony_invalid`, plus the passkey codes
of `agent_core.passkey.errors` (`client_data_invalid`, `challenge_mismatch`, `origin_mismatch`,
`attestation_invalid`, `authenticator_data_invalid`, `rp_id_mismatch`, `user_presence_missing`,
`user_verification_missing`, `credential_invalid`, `statement_invalid`, `certificate_expiry_invalid`,
`counter_regressed`). 401: `signature_missing`, `key_unknown`, `key_revoked`, `time_skew`, `signature_invalid`,
`nonce_replayed`, `session_expired`, `unauthorized`. 403: `forbidden`, `last_admin`, `last_passkey`,
`device_not_assigned`. 404: `not_found`, `invite_unknown`. 409: `id_conflict`, `event_conflict`, `seq_conflict`,
`version_conflict`, `origin_seq_gap`, `origin_seq_conflict`, `no_device` (no longer answered, ADR-075), `already_assigned`, `rotation_required`, `placement_invalid` (a chosen VM that is no live VM, or a chosen device closed for new sessions). 403 also: `placement_forbidden`, `confirmation_required` (a step of the person without the person's confirmation of the request, ADR-1750 gap G1).
410: `invite_expired`. 413: `size_exceeded`, `quota_exceeded` (a context checkpoint over its quota, `detail.quota`, ADR-072 §6; the links of a task; a statement of a read with a query stopped at its time, scope `query`, ADR-906 §6). 429: `rate_limited`. 503: `unavailable` (with `detail.reason` `device_short` and `Retry-After` for an operation registration while its task moves, ADR-631, §8.3).
Backup state (§4.1, contracts/changes/HEALTH-BACKUP.md): `backup_unhealthy` (503, `detail.status`, `detail.reasons`, `detail.last_success_at`, `detail.last_dump_at` and `detail.generations_fit`).
Additional: `platform_invite_required` (403), `platform_access_denied` (403), `no_device_available` (409), `invite_registered` (409, invitation already bound to another user), and every code of `04-crypto.md` §8 (e.g. `author_not_writer`, `invite_not_in_log`) with status 400 unless listed above.
Delegated agent access (`11-agent-access.md` §4): `pairing_unknown` (404), `pairing_gesture_required` (403), `claim_invalid` (401); pairing from another computer (§5.4 there, ADR-072): `handover_required` (400), `handover_unexpected` (400).
Own identity of the agent (ADR-082): `client_outdated` (409, the old confirmation form from a browser), `agent_batches_incomplete` (409, `detail.orgs` or the `CK` epoch in `detail.expected`), `agent_gen_mismatch` (409, the generation to sign in `detail.expected`);
the orchestrator on platform hardware (ADR-082 §6): `orchestrator_unavailable` (409, `detail.reason` one of `not_main`, `analysis` (a session of an analysis task, ADR-097 §2), `not_private`, `not_platform`, `not_running`, `not_requested`, `exists` (`POST /v1/tasks` with `orchestrator: true` while the user has a hosted orchestrator, ADR-763));
`forbidden` (403) with `detail.reason` `analysis` when the profile of an analysis task would be widened or cleared (ADR-097 §2).
Decisions of the devices (ADR-820, §4.5 and §4.11): `decision_ignored` (409) for a decision that runners below version 19, which ignore `decisions`, would not carry out: a device override of such a device (the pointer of the device), and, while the minimum runner version is below 19, a platform or kind default other than the former runner default (pointer `/value`).
VM packages (`13-work-vm.md` §2): `vm_size_invalid` (400, `detail.reason` `cores_missing`, `cores_not_offered` or `size_name` with the pointer of the field) for a request that creates a workgroup or changes its session VM without one of the offered sizes (`sizes` of `contracts/vm/packages.json`: 1, 2, 4, 8 or 12 cores); `cores_out_of_range` is the former code of an older hub.
Client-only codes (never sent by the hub): `login_automation_failed`, `prf_missing`, `log_rollback`, `log_fork`, `platform_root_mismatch`, `pairing_mismatch`, `decision_missing` (the runner refuses work whose decision the hub has not sent: `decision_missing <field>`, ADR-820, `contracts/changes/ADR-820-DECISIONS.md`).
All enumerations of this section are closed lists in `contracts/enums/` (`error-codes.json`, `operation-error-codes.json`, `session-failure-reasons.json`); every document and implementation references them.
Operation codes (in operation results): `unknown_type`, `params_invalid`, `repo_not_allowed`,
`repo_not_accessible`, `branch_protected`, `branch_exists`, `non_fast_forward`, `path_invalid`, `secret_detected`,
`size_exceeded`, `github_not_connected`, `not_found`, `limit_exceeded`, `budget_exceeded`, `rights_denied`,
`hub_unreachable`, `upstream_error`, `timeout`, `model_not_allowed`, `combination_unavailable` (a `subagent.request` of a task pinned to a further agent program, detail `subagents`, ADR-1027 §13), `credit_exhausted` (`12-billing.md` §7), `repo_read_only` (the identity may only read the repository and no fork can be used, HOT-33), `host_offline` (the owner's laptop bridge is not connected;
the host operations of ADR-904 stages S4a and S4b), `label_forbidden` (the operation would add the label `ci` to a pull request without a defect-free Review 1 comment of its current head, or to an issue; ADR-983),
`review_duplicate` (a review comment that repeats a review of the same kind for the same head with the same result - its number of defects, for Review 2 also its `blocks_merge` -, or whose repetition the hub cannot rule out; a Review 2 of another known model is no repetition, an unknown model on either side is one; ADR-1145).
`vm_size_invalid` (a `workvm.request`, `test.run` or a work VM tool that must obtain a VM names no cores and no declaration with `cpus` while the hub names no default `default_cpus`, a declaration without cores, names cores that are no size of the table of the device's class, a size name, or a RAM or disk that does not follow from the cores).
With the hub's default such a request without a size gets 1 core; the runner refuses an invalid size before any other check (`13-work-vm.md` §2).
`merge_release_base` (the hub refuses a `github.merge` of a release, which only a person merges: a pull request into `staging` or `main`, or one from `develop`, `staging` or `main` of the same repository into any base, also when its base or head cannot be read; ADR-695 addendum of 2026-12-14).
`runner_outdated` (the hub refuses a registration of a runner older than its release that does not send what the hub needs to judge the operation; only to a device that announced `code.runner_outdated`, with `runner_outdated: {needs}`; `contracts/changes/RUNNER-OUTDATED.md`).
Every other device reads for it the code of the same refusal before, by the operation's type (`params_invalid`, for a `github.merge` `rights_denied`), also in its lists of operations.
`params_lost` (the hub cannot route a registration that names `handover` to the central executor of the operation's route, which kept the parameters of its pre-check: nothing ran, and a new attempt starts with a new route; §8.3, ADR-538 §4b point 1).
`question_needs_reason` (a `human.question`, `human.approval` or `person.request` of a main session whose `reason` is none of the hub's question rule while it names one; the runner's pre-check, §9, ADR-2194; a guest without the change `WORK-THROUGH` reads it as `params_invalid` with the same message).
Session failure reasons (in `session.state_reason`):
`model_access_unavailable`, `vm_start_failed`, `vm_set_aside` (the workgroup's VM was set aside after a failed restart
and no replacement could be made, HOT-34), `guest_unreachable`, `sandbox_failed`, `agent_start_failed`,
`agent_exited`, `prompt_refused`, `delivery_failed`, `device_offline`, `device_shutdown`, `capacity_exhausted`,
`runtime_exceeded`, `budget_exceeded`, `credit_exhausted` (also a task's `scheduling` reason, `12-billing.md` §7), `oom`, `unassigned`, `stalled` (written by the hub's watchdog, §4.6.6), `device_short` (the device released the session so that its task moves to a device with room, `stopping` and `stopped`, never `failed`; ADR-631, §4.6.3;
also the operation code with which a cut turn's waiting `workvm.request` ends), `skills_unavailable` (the organization's skill source could not be resolved, read or validated, or the guest lacks the change `ADR-433-skills`; ADR-433 §5 - no automatic next attempt, the admins are notified with `skills.failed`).
Additional operation codes: `tree_mismatch`, `no_changes`; `identity_forbidden` and `identity_unavailable` (KOR-47,
ADR-078); `conflict_markers`, `conflicts_unresolved`, `merge_outdated`, `merge_pending`, `merge_unsupported`,
`workspace_dirty` (KOR-48, ADR-084 §4); `mode_not_instructed`, `mode_needs` (KOR-75, ADR-098 §3).
Additional: `identity_forbidden` (403, a GitHub identity the caller may not choose there; KOR-47); working modes (KOR-75, ADR-098 §3): `mode_needs` (409, `detail.modes`), `mode_needs_instruction` (403, an agent paired in a session); links between tasks (ADR-455 §4): `conflict` (409, the
same pair and kind under another link ID); direct messages (ADR-1050 C4): `conflict` (409, `detail.reason`
`readers_changed` with `detail.readers`, the readers the hub expects).

## 12. Limits and timeouts (defaults; configurable only where marked)

Every route of the hub answers within 100 ms (section 1, "Response time").
Which calls are open and what a pull request that touches a call must show is stated in ADR-1191 section 6.

- Item: Ceremony TTL
  - Value: 300 s
- Item: Session certificate
  - Value: ≤ 12 h (43080 s issued)
- Item: Invitation expiry
  - Value: user 72 h, device 24 h, max 30 d (UI-selectable)
- Item: Device request expiry
  - Value: 15 min (12 hours for `terminal.attach`, 10 minutes for `telegram.link`, ADR-706)
- Item: Event ciphertext
  - Value: ≤ 256 KiB; terminal ≤ 64 KiB
- Item: SSE heartbeat / WS heartbeat
  - Value: 15 s / 15 s; device online window 30 s (a device's last heartbeat time is kept after it, §6.2)
- Item: Open browser live streams
  - Value: 32 per user and hub process (`429 rate_limited`, `Retry-After: 15`)
- Item: MCP `request_operation` wait
  - Value: 20 s; `get_operation` ≤ 30 s
- Item: MCP reads per session (guest)
  - Value: token bucket: burst 120, 2/s (`rate_limited`); journaled refusals per session: the same bucket
- Item: MCP request body
  - Value: ≤ 1 MiB, checked after the authentication (`413 size_exceeded`, journaled)
- Item: Operation expiry
  - Value: 10 min in `received` (hub unreachable) ⇒ `expired` (`hub_unreachable`); 30 min in `accepted` without `executing` ⇒ `expired`
- Item: Guest journal long poll
  - Value: ≤ 25 s
- Item: Session idle → suspend
  - Value: 30 min (the hub's decision `idle.session_s`, ADR-820)
- Item: VM idle → stop
  - Value: 30 min (the hub's decision `idle.vm_s`, ADR-820)
- Item: Subagents
  - Value: settings of the hub, 0 = no limit (ADR-088 §2): `AGENT_HUB_SUBAGENT_MAX_DEPTH` (default 5), `…_MAX_RUNNING` per task (50; children not ended and not suspended), `…_MAX_TOTAL` per task (0), `…_MAX_RUNTIME_SECONDS` per child (0); published in `/v1/config` `limits` and the device state section `limits`
- Item: Context checkpoints (ADR-072 §6)
  - Value: chunk ≤ 2 MiB of compressed plaintext (sealed + 28 B); per checkpoint 32 MiB (ADR-111 addendum 2026-12-08), 1 per task in the live tables (`AGENT_HUB_CONTEXT_KEEP`) and 30 days after the task closed, 200 GiB per organisation (config `AGENT_HUB_CONTEXT_*`); no log is stored since 2026-12-12 (ADR-080 addendum of 2026-12-12; `AGENT_HUB_LOG_*` bound nothing);
    an upload without a new chunk for 6 h is removed (job `contexts.expire`, every 10 min); since E-66 every such removal is a move into the archives `context_*_removed`
- Item: List reads (ADR-086 §2)
  - Value: pages: events and logs ≤ 1000 (default 200), lists ≤ 200 (default 50); hard caps without paging: whiteboard history 10 000 events, invitations 1 000, device lists 10 000, the log of `GET /v1/platform/enrollments` 10 000 entries, monitoring overview 2 000 sessions; UI health read 10 000 rows
- Item: UI health report
  - Value: body ≤ 8 KiB, ≤ 64 views; per view `count` ≤ 100 000, `blocked_ms` ≤ 3 600 000, `max_bucket` ≤ 6; versions other than the hub's own count as `other`; read for at most 90 days, kept (E-66); anonymous rate limit
