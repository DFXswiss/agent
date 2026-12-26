# ADR-775: Sessions read production logs through the hub - one hub login, released per workgroup, pass-through, the permitted provider families only

Status: Proposed (2026-12-07); amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md)
(2026-12-10, rule E-73): §3 - the hub decides the model access of every session, so the rule "after a read the logs
stay with Anthropic" lives in the hub's decision (`agent_hub.models.access`: `walk` with `logs`, `LOGS_READ`) and in
the runner's own check of an ordered start or resume outside Anthropic (`agent_runner.model.ordered.outside`, which
refuses the order with `access_refused` `logs_read` and makes the claim); the runner's walk named below is gone
Amended by [ADR-1284](1284-the-least-strained-device-first.md) (2026-12-15): the gate `AGENT_HUB_CAPACITY_MOVE` is removed, so §3's `outside_claims` is sent whenever the hub holds a login at the log store.
Amended on 2026-12-23 (section "Amendment of 2026-12-23" below): §3 - the second agent program's provider family `openai` is treated exactly like the first program's family `claude`; "Anthropic only" reads "the permitted provider families only" (`LOG_PROVIDERS`), DFX access and every other family stay outside.

- [KONZEPT](../KONZEPT.md): [§5 Punkt 2](../KONZEPT.md#k-5-b2) and [§5 Punkt 4](../KONZEPT.md#k-5-b4) (the one exception, [A24](../KONZEPT.md#a-24): the hub sees the query and relays its result), [§10 Punkt 3](../KONZEPT.md#k-10-b3), [E-05](../KONZEPT.md#e-05), [E-31](../KONZEPT.md#e-31), [E-62](../KONZEPT.md#e-62)
- Deviates from DESIGN.md: no
- Summary: A session queries the production logs (Loki) with the read-only operation `loki.query`; the runner checks the time range and the rule of the permitted provider families and relays the attempt to the hub (`POST /v1/device/loki/query`), and the hub runs the one `GET` of `query_range` with the platform's only log login `agent-hub`, held by the hub alone.
  The result passes through the hub's memory to the session, whose history keeps it sealed under the workgroup key; the hub keeps the query's text and metadata (`hub.log_query`) and the audit `loki.read`, never a line.
  A workgroup's sessions query only after an admin of its organization released it (`PUT /v1/workgroups/{wg}/logs`, off by default).
  Bounds per query and per person, task and hub.

## Context

- **Decision of the CEO, 2026-12-07:** platform sessions may read the DFX production logs.
  It reverts the owner's
  decision of 2026-12-04 ("no log access for platform agents"), which had closed the first attempt
  (DFXswiss/agent#527, the owner's sealed login used by the device) unmerged.
- The decisions taken with it: the query runs **on the hub**, with **one** read login `agent-hub` that only the hub
  holds (server-side secret, never in a repository, never on a runner); **pass-through only** - the hub sees a result
  only in memory while it relays it; **release per workgroup**, off by default; **audit** of every query with task,
  session, person, workgroup, time range and query text, never a line; **all production streams**, with bounds; the
  **Anthropic-only** rule of #527 stays.
- Rule E-62 ([ADR-538](538-a-runner-is-only-hardware.md)): a runner device holds no credential and runs no operation
  with one.
  The hub is no runner device; the central executor of ADR-538 does not run yet, and the hub is the one
  central place that already holds server-side secrets.
  A per-owner credential sealed under the owner's `CK` (the form
  of #527 and of `dfx.debug`, [ADR-110](110-dfx-debug-queries-by-the-platform.md)) would need a device that opens it.

## Decision

### 1. The hub runs the query, the device relays it

`loki.query` is an operation type of class `read`, no dedupe, no work VM.
The runner registers it like every operation
(the hub's checks H1-H6 and the rights profile, ADR-094) and, when it executes an attempt, sends `POST
/v1/device/loki/query` `{operation_id, session_id, attempt, params}` to the hub.
The hub admits it, sends the one
request to the log store with its login, shapes the answer and answers `{outcome: "ok", result}` or `{outcome:
"failed", code, message, retryable}`; the runner makes that the operation's result or failure.
Neither the login nor
the address of the log store ever reaches a runner, a VM or a session.
Sessions use `request_operation` (no MCP tool),
like `dfx.debug`.

### 2. One hub login, configured

`AGENT_HUB_LOKI_URL` (an `https` base URL), `AGENT_HUB_LOKI_USER` (default `agent-hub`) and `AGENT_HUB_LOKI_PASSWORD`
(the secret) are settings of the hub process.
The password is generated on the hub's host and kept only in the
hub's environment file there; it has no copy in a vault (a renewable value gets no second copy), and only its hash
leaves the host, to the log store.
URL and password come together or not at all;
without them every query is refused `upstream_error` ("no login at the log store configured").
The URL is
configuration only, so a move of the log store is a change of one setting.
The log store admits `agent-hub` to
`GET /loki/api/v1/query_range` only (its own configuration).

When the log store sits behind Cloudflare Access, `AGENT_HUB_LOKI_ACCESS_CLIENT_ID` and
`AGENT_HUB_LOKI_ACCESS_CLIENT_SECRET` hold the hub's service token; the hub then sends them as `CF-Access-Client-Id`
and `CF-Access-Client-Secret` on every request of `loki.query`.
Both unset: no such header (a store without Access).
Exactly one of them, or the pair without URL and password, is refused at the start: the hub does not start, and the
error names the variables, never a value.
The values live in the same environment file as the password, have no vault
copy either (Cloudflare shows the secret only when the token is created), and are never printed, logged or audited.

### 3. Who may read

- **Release per workgroup** (`hub.logs_release`, rule E-31): an admin of the workgroup's organization switches it on
  or off (`PUT /v1/workgroups/{wg}/logs {enabled}`, web: the workgroup's settings, section "Production logs"; agent
  tool: `agent-platform wg logs --wg <id> --on|--off`); nothing is released by default.
  A change is audited
  `logs.release`.
  Switching it off keeps the workgroup's row with `enabled` false and who changed it last: the hub
  deletes nothing it received (rule E-66).
- The hub admits an attempt only for a registered `loki.query` of that session on the asking device that is
  `accepted` or `executing`, whose session has not ended and whose task is not closed.
- **The permitted provider families only.**
  Production logs may carry personal data; the exception that admits them to a model covers the permitted provider
  families only: the first program's family `claude` and the second program's
  family `openai`, each on its own access kinds (`agent_hub.agents.combinations.LOG_PROVIDERS`, the runner's twin
  `agent_runner.model.provision.LOG_PROVIDERS`).
  The runner refuses (`rights_denied`) a session whose recorded model access is not an own access of such a family
  (`api_key`, `subscription`, of a program whose family is permitted) and a read while any session of the task that
  has not ended runs outside them, on no known access or is resuming (`agent_runner.loki.access`, pre-check and
  executor); the hub checks the same rule over its own records of the task's sessions before it queries.
  The hub learns a session's access from its transition reports, which come through the device's outbox, while the
  query comes by its own request: a query sent right after a start can be checked before the report that names the
  access is applied.
  So when the only sessions against a query are ones whose access the hub does not know yet - none reported, or
  `resuming`, whose new access is reported only once it runs again - the hub refuses it retryable (`rights_denied`,
  "not reported yet, the platform tries again"; `agent_hub.loki.service.NOT_KNOWN`) and the runner asks again as its
  next attempt (`RETRY_DELAYS` of the pipeline); a refused attempt stores no `hub.log_query` row, so the next one is
  free to run.
  A session with a known access outside, an open claim or another provider family keeps the refusal final, also next
  to one whose access is not known.
  The rule itself is unchanged: no query is admitted, and no result relayed, while any access is unknown, and every
  refused attempt is audited.
  **After a read the logs stay with the permitted provider families:** once a `loki.query` of a task is executing or
  succeeded on a device, no start, resume, fallback or subagent of that task moves to an access outside them - DFX
  access, a family outside the list (`agent_runner.loki.reads`; taken from #527; since ADR-818 the hub orders no such
  access, `agent_hub.models.access` `LOGS_READ`, and the runner's check refuses one,
  `agent_runner.model.ordered.outside`).
  That local mark, the query's row in `runner.operation`, holds on the device that ran it from the
  moment the query executes; it goes with the task's local traces when the task is closed, and another device never
  had it.
  The lasting mark is therefore the hub's: every session entry of a task in `GET /v1/device/state` carries
  `logs_read: true` once `hub.log_query` holds an attempt of that task that answered or has not finished (outcome `ok`
  or none yet; `agent_hub.sessions.device_state`).
  The hub never deletes that record (rule E-66), so a closed task
  that is prompted again, or that continues on another device, still never starts outside the permitted provider
  families (`agent_runner.model.policy.logs_read`, taken by `model.access.logs_read` next to the local mark).
- Across devices (a child placed on another device, ADR-631) that device learns `logs_read` only with its next
  desired state, so a session of the task there may resume onto another access after that fetch.
  The hub checks the
  task's sessions twice: at the admission and again before it relays the store's answer
  (`agent_hub.loki.service.withheld`); a session whose resume or move outside the permitted access the hub
  already knows at that moment withholds the result (`rights_denied`; the attempt stays recorded `ok`, so `logs_read`
  stays set).
  The second check covers every condition of the admission that may have ended meanwhile: a release that was revoked, an operation that is no longer open, a session that ended and a task that was closed withhold the result the same way, each with the refusal of the admission.
  Both checks see only what the other device has reported: it queues the `resuming` state in its outbox
  after it chose the access, and the report reaches the hub asynchronously (later still while that device is
  offline).
  So any resume on the other device before its next desired state whose report reaches the hub after the
  second check - whenever it began - would still get through.
  The claim closes that (LOKI-02, #872): while the hub
  may place sessions of one task on several devices (`AGENT_HUB_CAPACITY_MOVE`) and holds a login at the log store, it
  sends `outside_claims` in the desired state, and a device claims every start or resume of a session on an access
  outside the permitted one at `POST /v1/device/loki/claim` before it makes it (`agent_runner.loki.claims`, called by
  the runner's check of an ordered start or resume on DFX access, `agent_runner.model.ordered.outside`, ADR-818).
  The
  hub decides the claim under the lock of the admission (`agent_hub.loki.claims`): it refuses it while a log query of
  the task answered or is open - the device refuses the order (`access_refused` `logs_read`) as for its own mark, and
  the hub decides again without DFX access -, else it records it (`hub.session.outside_claimed_at`, migration
  `0108_outside_claims`, with the position of the device's outbox at the claim), and the admission counts that session
  as outside while the claim is open (`service.CLAIM_OPEN`).
  The claim closes when the hub applies a transition of the
  session that changes its state, other than `resuming`, that the device wrote after it (`claims.answered`; a report of
  the current state again - a resync - stores no access, so it closes nothing): the hub applies a device's items
  in their order, so a report written before the claim that arrives late never closes it, and a transition written
  after it names the new access (a start, a start set up again on another VM - HOT-42, `Starter.restart` - and a
  resume store the chosen access before they create the guest session; the position is read under the outbox's
  numbering lock, so an item numbered before the claim and committed after it still counts below it).
  So a claim and an admission never interleave, and neither depends on how soon a report arrives.
  A claim the hub
  does not answer moves nothing outside: the start or resume is tried again (`model.access.ClaimUnanswered`; a start
  up to `CLAIM_ATTEMPTS` times within its turn, a resume up to `MAX_ATTEMPTS`), then the session fails
  `model_access_unavailable`; a start set up again on another VM ends `model_access_unavailable` at once.
  The
  condition of
  its rollout: this change is live on the hub and on every runner before `AGENT_HUB_CAPACITY_MOVE` is switched on
  together with a workgroup released for production logs - an older runner does not claim.

### 4. The query

- Parameters (`contracts/ops/objects.json#/$defs/params_loki_query`): `query` (LogQL, printable, 1-2048 characters);
  either `since_minutes` (1-1440, default 60) or `start` and `end` (at most 24 h apart, `end` at most 60 s ahead,
  `start` at most 30 days back - the store keeps 30 days); `limit` 1-1000 (default 100); `direction` `backward`
  (default) or `forward`; `step` 1-3600 s. The runner checks them formally (`params_invalid` with pointers); the hub
  checks them again (`agent_hub.loki.params`), because it does not trust a device and cannot import the runner.
- The request: `GET {url}/loki/api/v1/query_range` with Basic authentication and, when the service token of section 2
  is set, `CF-Access-Client-Id` and `CF-Access-Client-Secret`, no redirects, one total deadline of
  20 s (below the runner's 30 s for its request to the hub), the answer read as a stream of at most 16 MiB (beyond:
  `upstream_error` asking for a narrower query).
  Parsing and shaping run in a worker thread, never on the hub's event
  loop.
  There is no other path and no other method.
  Since #2868 the request does not wait for the log store: a device that announced `loki.pending` gets `{outcome: "pending"}` as soon as the attempt is admitted, the hub runs the query after the request, and the device asks again with the same body.
  See `contracts/changes/LOKI-PENDING.md`, rule [E-87](../KONZEPT.md#e-87), [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) section 4.
  The request of an older runner still waits for it, up to the deadline of 20 s, until no such runner is left.
- The result `{result_type, entries: [{ts, labels, line}], series: [{labels, values}], rows_total, truncated}`: the
  streams merged and ordered by time in the requested direction (each line cut to 2000 characters, at most `limit`),
  or the series of a metric query; at most 200 KiB.
- The store's refusals in plain words (E-05): `400` -> `params_invalid` with the store's message (secrets replaced by
  `[hidden]`); `401`/`403` -> `upstream_error` naming the operator's remedy; `429`/`5xx` -> `upstream_error`,
  retryable; no answer -> `timeout`, retryable; anything else -> `upstream_error`.

### 5. Bounds, record and audit

- **Bounds** (the hub, over `hub.log_query` under one transaction lock): at most 4 queries of the whole hub at the
  store at once (retryable), 2 of one task owner at once, 20 of one task owner and 20 of one task per minute
  (`limit_exceeded`).
  An attempt that did not finish within 120 s no longer counts as open (a hub restart under it).
  These sit well inside the store's own limits (query timeout 1 min, 5000 entries, no length limit on the log store).
  The bounds of `dfx.debug` (`agent_runner/dfxdebug/limits.py`, `MAX_RUNNING`, `MAX_PER_MINUTE`, `check`) are not
  reused, as REVIEW.md "Deviation" asks to name: that element has a different job - the runner's pre-check of one
  device, counting the `runner.operation` rows of the owner's sessions on that device for the DFX API sign-in.
  The
  log store's login is the hub's own, used for the queries of every device, so the hub must count all of them in its
  own store (`hub.log_query`), and the hub cannot import the runner (`tests/platform/test_import_boundaries.py`).
- **Record** (`hub.log_query`, one row per attempt, migration `0106_production_logs`): task, session, task owner, the
  person of the turn, device, workgroup, the LogQL text, time range, limit, direction, outcome and the number of
  entries; never a line, a label value or any other part of the result.
  The workgroup's readers see it newest first
  (`GET /v1/workgroups/{wg}/logs`, the web's "Production logs" section) - the same audience that reads the task
  histories with the results.
  An attempt runs once (`(operation_id, attempt)`); a repeat of an
  attempt that ran (the device's client sends an identical body once more after a broken reused connection) is
  `upstream_error`, retryable, so the operation goes on with its next attempt.
- **Audit** `loki.read` (actor the session, on behalf of the person of its turn; target the operation), twice per
  admitted attempt: as it starts, in the same transaction that stores the record (outcome `started`, the time range,
  its length, the limit, the direction and the SHA-256 of the query text, which binds the chained row to the record),
  so a query that ran is in the chain also when the hub stops before it ends; and as it ends (the outcome and the
  number of entries).
  The audit chain stays metadata only (02-data-model.md section 2.9): the text lives in the
  record.
  Refusals of the hub at the admission are audited once with result `denied` and the refusal's code; a result
  withheld by the second check after the store answered (§3) keeps the record and both audit rows of an admitted
  attempt (`ok` with the entry count) and only the answer is `rights_denied`.
  An ask for the answer of an accepted query changes nothing: the windowed `request.write` of the request is its audit ([ADR-063](063-audit-completeness-and-volume.md) section 1).
  The runner maps a refusal
  of the hub's endpoint itself (`404` for an operation the hub does not know, `400`, `403`) to `upstream_error`, not
  retried; `429`/`5xx` and transport errors to `hub_unreachable`, retried.
- **Pass-through.**
  The hub holds a result only in the memory of its process - of the request that relays it, or until the device took it, at most 60 s after the query ended (`agent_hub.loki.pending`): no table, cache, log
  line, metric label or error text receives it.
  One process holds at most 64 accepted queries and their answers (at most 12.5 MiB): the admission reserves the place first and answers `limit_exceeded`, retryable, when none is free, so no kept answer is dropped for a newer one.
  A hub that stops in order ends its running queries first, and each one still records its outcome.
  The session's history keeps it sealed under the workgroup key like
  every result (04-crypto.md section 4.3).

### 6. Rights profiles

`loki.query` is of class `read`: the built-in roles keep it; a profile whose operation list leaves it out forbids it
(ADR-094 section 3).

## Amendment of 2026-12-23: the second program's family is treated like the first

The first and the second agent program's provider families are treated alike: no rule treats the two
differently.
This holds for every session, also for Review 2 after a task read production logs (ADR-1882).

- **One closed list.**
  The provider families whose sessions may read production logs and may run once their task has
  read them are `claude` (the first program) and `openai` (the second program), each on its own access kinds
  `subscription` and `api_key` (an owner's own record or an organization's subscription): `LOG_PROVIDERS` and
  `logs_permitted` in `agent_hub.agents.combinations`.
  The import boundaries let hub and runner share no module
  (`tests/platform/test_import_boundaries.py`), so the runner keeps the same list in
  `agent_runner.model.provision.LOG_PROVIDERS` (with `LOG_PROGRAMS`, the programs of those families), and
  `tests/platform/test_log_providers.py` keeps both equal.
- **Still outside, fail closed:** DFX access (`platform`, family `openrouter`), the relayed family `google` and any
  family or program the list does not name.
  The hub's own decision bars them, not only a runner's check: a session
  pinned to the relayed family gets no access (`model_quota_exhausted`) once its task has read production logs,
  whatever its record and relay (`agent_hub.models.access._fixed` with `_logs_bar`).
- **Both directions.**
  A session of the second program's family reads production logs exactly like a first-program
  session (`agent_hub.loki.service` step 4, `OTHER_PROVIDER` by `provider_family`; `agent_runner.loki.access`,
  `loki.reads.task_outside` with `LOG_PROGRAMS`).
  A task that has read them keeps the second program's access for its
  main session, its subagents, its reviewer of ADR-1882 and their retries (`agent_hub.models.access._program_order`,
  `_logs_bar`, `_holds`, `Reader._former_program`; `agent_hub.sessions.child_retry`; `agent_runner.model.ordered`
  makes no check of production logs for it, as for the first program's own access).
- **Review 2.**
  The fallback reason `logs_read` of ADR-1882 is no longer decided; the value stays readable in
  `hub.review2_fallback`, the device state's contract and the code (`review2_fallback.REASONS`; `DECIDED` names the
  reasons the hub decides), so old rows and older runners meet no unknown value.
- **No wire format changes.**
  `logs_read` of the desired state, `outside_claims`, the claim and the reason `logs_read` of
  `access_refused` keep their form; the reason is still sent for DFX access.
- **Rollout and an older side.**
  The older side keeps the stricter rule, and nothing new makes it admit a third family.
  The hub goes first: an older runner refuses an order of the second program's family for a task that has read
  production logs (`access_refused` `logs_read`) and refuses a log read of such a session (`rights_denied`), so such a
  session fails at its start as before until its runner is updated, and a reviewer that fails before it works falls
  back with `start_failed`.
  A newer runner under an older hub starts nothing the older hub does not order and is
  refused every log read the older hub refuses.

## Consequences

- The hub sees the query text and the result in plaintext while it runs a query (04-crypto.md section 7 names it); it
  stores the text and the metadata, never the result.
- The bundled contracts change (LOKI-01): an older guest refuses the type locally (`unknown_type`), an older hub
  refuses the registration (`unknown_type`).
- Go-live needs the operator: the login `agent-hub` at the log store, the login settings (URL, user, password) and,
  when the store sits behind Cloudflare Access, the service-token pair (section 2), and the hub's way out to the
  store (in the operator's infrastructure repositories), then the release of a workgroup - and that only once ADR-776
  (the wipe of a closed task) and its follow-up #883 (the guest session folders, the guest journal and the per-task VM
  disks under the task key) are live on every runner (ADR-776 section 4), so no line of the logs outlives its task on
  runner hardware.
- Not part of this decision: any other path of the log store (labels, series, tail), a release to single persons.

## Alternatives considered

- The owner's sealed login used by the device (#527): a runner device would hold and use a credential (E-62) and each
  person would keep a login of their own.
- One login per person `<who>-platform` at the log store: many secrets for one audience; the hub's audit already names
  task, session and person.
- A `logcli` in the work VM: the password would sit in a VM (§10 point 3).
- The query text in the audit row itself: the chain is metadata only and a detail value holds at most 256 characters;
  the record with its hash in the row keeps both.

## Deviation from DESIGN.md

None.
