# ADR-063: The audit is complete by construction and records actions, not traffic

Status: Accepted (2026-11-24)

- [KONZEPT](../KONZEPT.md): [§6](../KONZEPT.md#k-6), [§8](../KONZEPT.md#k-8), [§10](../KONZEPT.md#k-10)
- Deviates from DESIGN.md: no
- Summary: The audit is complete by construction: the request pipeline settles every write (own row, else `request.write`; refusals `request.refused` after the rollback); reads recorded before the answer with repeats counted (`audit.repeat`); the session's own events summarised per session and scope (`event.append_batch`).
  Since the addendum of 2026-12-15 (section 4) the summary also counts the device's records `workvm.run`, `workvm.state`, `operation.params` and `operation.result`.
  Since the amendment of 2027-01-01 (section 4) an operation leaves one audit row, the row of its end.
  Since [ADR-3022](3022-what-the-hub-stops-keeping.md) work VMs write no events, and the pulls of a device in one window are one row whatever they filter by.

## Context
- The concept requires every action, change and execution to be recorded with actor, time, task, session, workgroup,
  device, target, result and changes ([KONZEPT §6 point 4](../KONZEPT.md#k-6-b4)),
  reads as well ([§8 point 6](../KONZEPT.md#k-8-b6)) and
  blocked attempts ([§10 point 8](../KONZEPT.md#k-10-b8)).
  Rule [E-19](../KONZEPT.md#e-19) asks to exclude the class of
  error, not the single case.
- The concept review (AUD-03, gap L5) found the audit incomplete: six writing routes had no audit row
  (`PUT /v1/me/settings`, `PUT /v1/me/bundles/passkey:*`, `POST /v1/wraps`, `POST /v1/device/wraps`,
  `POST /v1/notifications/read` from a browser, `POST /v1/me/recovery/begin`; also `POST /v1/agent-pairings` and the
  WebAuthn `begin` ceremonies).
  A refused write left no trace: its rows were written in the route's transaction and
  rolled back with it; only the login, a bad recovery proof, outbox items and operation contents were audited on
  refusal.
  `GET /v1/stream` (live chat, terminal, monitoring) wrote no read row.
  The read log was "best effort": a
  queue of up to 10 000 rows written within one second, dropped on overflow and lost when the process ended.
- At the same time the chain grew from 9 600 to 30 700 rows in one hour of operation (checkout tests): one
  `event.append` row per stored event and one `read.<resource>` row per authenticated `GET` (every page view, every
  poll of the web and the runner).
  An audit that records traffic hides the actions it should prove.
- Constraints: the chain stays one gapless, hash-linked sequence (`02-data-model.md` §2.9); the hub stays
  zero-knowledge (details are metadata only); old rows keep their hashes; old clients and runners keep working against
  the new hub (forward and backward compatible).

## Decision

### 1. Every write request leaves a row – enforced by the request pipeline, not by each route
- The pipeline (`agent_hub.http.pipeline`) runs every `POST`, `PUT`, `PATCH` and `DELETE` that reached a route under
  a request-scoped recorder (`agent_hub.audit.recorder`): `append_audit` notes `(seq, hash, result)` of each row the
  request appends.
  The response of a write is held until the route has finished (it already is for signed requests),
  then the pipeline asks the database which of the noted rows were committed (one indexed query).
- **Refusal** (status ≥ 400, or an exception of the route): unless a committed row of the request has a result other
  than `ok`, the pipeline appends `request.refused` **in its own transaction, after the route's transaction rolled
  back**: actor and agent of the request, the IDs it named (organization, workgroup, task, session from path and query
  parameters), target = the last path parameter (of a piece its object, see the amendment of 2026-12-25 below), result
  `denied` (401, 403, 404), `failed` (≥ 500) or `rejected` (other 4xx), detail `{method, route, status, code}`
  (`route` is the path template, never the path; `code` the error
  code of the answer from the closed list of `contracts/enums/`).
- **Placement of refused rows** (reads and writes): the IDs a refused request named are kept only when they belong to
  an organization the actor is an active member of (looked up from the most specific named ID, like the placement of
  successful reads).
  Otherwise the row keeps actor and target but no organization, workgroup, task or session: a
  stranger cannot write rows into another organization's audit view, and the operator still sees every refusal in
  the chain.
- **Success** without a committed row: the pipeline appends `request.write` (same fields, result `ok`).
  That row is the
  audit of a request whose handler declared it an idempotent repeat that changed nothing
  (`agent_hub.audit.recorder.unchanged`: a replayed event, invite, task, operation registration, enrollment, an
  agent's repeated claim, ...) and of the routes of `agent_hub/audit/generic_routes.py:GENERIC` (the WebAuthn `begin`
  ceremonies and `POST /v1/recovery/finish`, which create challenges; the device outbox and the device-request
  responses, whose telemetry and encrypted parts have their own records).
  A request that stored only the session's
  own events (`recorder.deferred`, §4) needs no pipeline row.
  For anything else a missing row is a defect: logged and
  counted per route in the process (`agent_hub.http.writelog.UNAUDITED`).
- **Windows**: `request.write` and `request.refused` go through the windows of the read log (§3): the first row of a
  key - actor, route, code, IDs, target, query - is written at once, identical repeats within 300 s are counted in
  `audit.repeat`.
  A device that pushes telemetry every few seconds or a client that repeats the same refused request
  therefore adds one row and a count per window, not one row per request; a killed process loses only the counts of
  its open windows, never a first row.
- **Amendment of 2026-12-25** (task 01a2a95c, #2770, ADR-1191): the accepted pieces of an object are written in another form; the content of the record stays.
  It holds for exactly the two routes that take one sealed piece of an object, `PUT /v1/device/contexts/{object}/chunks/{index}` and `PUT /v1/workgroups/{wg}/attachments/{object}/chunks/{index}`.
  - Why: their rows named "piece 3" and not of what, because the target was the last path parameter.
    One upload left a row per position, 128 for a checkpoint of 32 MiB, and as many `audit.repeat` rows, and each of these first rows waited for the chain's global lock.
  - An accepted piece: the pieces of one object, actor and window of 300 s are one `request.write` with the object as target.
    Its detail names `pieces` (how many positions), `positions` (which, for example `0-15,17`), `requests`, `repeated` (which position came again and how often, `3x2`) and `until` (the time of the last one); `at` is the time of the first.
    First and last are the earliest and the latest time of a request, in whatever order the pieces were stored: a request's time is taken before it waits for the row of its object.
    The row also names the organization, workgroup, device and, for a checkpoint, the task and session, which the rows of a checkpoint's pieces did not.
  - A refused piece: a `request.refused` of its own, at once, with the object as target, its code and its position in `piece`; an identical refusal within the window is counted in `audit.repeat` as before.
    A refusal for a quota (`session.context_refused`) names `piece` too.
  - What a reader can no longer learn: the time of each single piece between the first and the last of its row.
    Until the row is written the audit list does not show the pieces.
  - Where the positions are until then: in `hub.audit_piece_window` (migration `20261225101500_audit_piece_window`), added in the transaction that stores the piece, without the global lock (`agent_hub.audit.pieces`).
  - Who writes the row: the commit of the object in its own transaction, right before `session.context_saved` or `attachment.stored`; for an upload that is not committed the read log's sweep, every 5 s in every hub process, once the window is 300 s old.
    While another transaction holds the lock, the sweep stores the row in `hub.audit_read_wait` and a later pass appends it.
    A window with 16 separate ranges or 16 repeated positions ends early, so the texts always fit; the next piece opens another one, and no position is left out.
  - An object ID that comes again: the sender chooses the ID, and after an object is removed (a pruned checkpoint, an expired upload) the hub takes another one under it.
    The first piece of an object ends every window an earlier object of its ID left open, so no row names pieces of two objects; the ended window gets a row of its own.
    A checkpoint and an attachment with one ID have windows of their own, and each commit writes only those of its route.
  - A stop of the hub loses nothing: the window is committed, and the next sweep of any hub process writes it.
    Before, a killed process lost the repeat counts of these requests.
  - A window that is over and not written yet, for example because every sweep fails, is counted in `reads_waiting` of `GET /v1/orgs/{org}/audit/verify` as one waiting row (#3468).
    The verification therefore never says that nothing waits while the row of such a window is missing; an open window is not over and is not counted.
  - The row of a refused piece takes the way of the read log's rows of section 3 while the lock is held (`agent_hub.audit.readwait.PIECE_ROUTES`, migration `20261225094600_audit_wait_pieces`), so neither an accepted nor such a refused piece waits for a writer of the chain.
    A refusal for a quota writes its own row and still waits, as the commit does.
  - Reads are unchanged: the position stays in the key of a `GET`, because reading many pages is many rows (section 3).
- **Amendment of 2026-12-27** (#3301, ADR-1191 V17), for `POST /v1/device/pr-watch` alone: a report that audits nothing records the first `request.write` of its key in its own transaction, at its end (`agent_hub.http.writelog.append_first`).
  - Before, the pipeline wrote that row in a second transaction, so the answer waited for two durable commits, once per device and window.
  - The row, its window and the counting of repeats are the same, and the row is committed before the answer leaves.
    Only two first reports of a device at the same moment can leave two rows, where one row and a count stood before.
  - While another transaction holds the audit lock, the row takes the way of the read log's rows of section 3: the report's transaction stores it in `hub.audit_read_wait` (`agent_hub.audit.readwait.PR_WATCH_ROUTE`, migration `20261227153000_audit_wait_pr_watch`), and the read log's sweep appends it.
    The first row of a refused report waits there the same way, in a transaction of its own.
- Not audited per request: requests that fail before a principal is known (no or a broken signature, the source's
  rate limit, a body over the limit, an unknown route) – they name no verified actor (a claimed key ID is attacker
  data) and are bounded by the failed-signature limit of the source – and `429 rate_limited` answers, so a flood
  cannot grow the chain beyond the rate limits of the keys and sources.
  An anonymous request that reached its route is
  audited as `anonymous`.
  The volume a single key can cause is at most what it caused before this decision (one row
  per distinct request in a window); the limits are those of 03-api.md §1.
- **Completeness test** (`tests/platform/hub/audit_api/test_completeness.py`): every mutating route of the app is
  called once as the principal its class requires with an invalid request and must leave exactly one refusal row
  (`request.refused` or the route's own); a fixture of the hub suite fails every test whose request produced a
  `request.write` for a route not in `GENERIC`, so a new route without its own audit fails the suite the first time
  its success path is tested (100 % coverage makes sure it is).

### 2. The six routes write domain rows
`settings.put` (`{model_access, model_id, locale}`: the new values, metadata already in clear at the hub),
`auth.passkey_bundle` (target the passkey credential), `wrap.put` (`{stored, ignored}`, by a user or a device),
`notification.read` for browsers too, `auth.recovery {step: "rotate_begin"}`, `agent.pairing` (anonymous, target the
pairing).
The contracts change additively (`contracts/changes/KOR-40.md`).

### 3. Reads: durable before the answer, repeats counted
- The first authenticated read of a **read key** – action, result, actor kind and ID, agent, device, the four scope IDs,
  the target and a fingerprint of the query (so paging and filters are distinct keys: reading many pages is many rows;
  the position of a polled feed is not, see the addendum of 2026-12-14 below) – within a window of
  one hour (`READ_COUNT_SECONDS`, amendment of 2027-01-01 below) is appended **before** the response leaves the hub; if that write fails the client gets
  `503 unavailable` instead of the data (no read without a record).
- Every further read with the same key in that window only increments a counter in memory.
  When the window ends (a
  sweep every 5 s, and at shutdown) a key with repeats gets one row `audit.repeat` with the same IDs and
  `{action, repeats, first_seq, window_s}`; `first_seq` links it to the first row.
  Distinct keys are bounded
  (`MAX_KEYS`, 50 000): beyond that the oldest windows are closed early – nothing is dropped.
- What can still be lost: the repeat count of windows open when the process is killed (not stopped).
  Since the amendment of 2026-12-18 below, also at a clean stop the repeat count of a window whose first row began to wait after the final passes began; the hub's log names each such loss (`unplaced`).
  The fact that the
  actor read that target in that window is durable; documented as accepted.
  Also lost: a repeat of an outbox read
  whose window ended before the push committed and whose own row (the fallback `ReadLog.admit` of `ReadLog.count`)
  then fails to write; the failure is logged (`Outcome.follow`) and the count dropped, the key's first row stays.
- The reads a session's runner reports through its outbox (`read.session.<tool>`, `agent_hub.outbox.handlers_audit`)
  use the same keys and windows (addendum of 2026-12-12, task 01a2699c): the first read of a key is appended in the
  push's transaction, an identical read while its window is open is counted after the push's commit.
  Before, every
  poll of `get_operation` or `get_subagent_result` was a row of its own (390 000 rows in one workgroup by
  2026-12-12).
- Addendum of 2026-12-14 (task 01a2699c, owner decision d): the position of a polled feed is no part of the read key.
  A route declares the query parameters that name where its reader stands in a feed (`read_cursor` of the route
  declaration, `agent_hub.http.routing`), and the fingerprint leaves them out (`agent_hub.http.readlog.query_key`):
  `cursor` of `GET /v1/device/pull` (which also names the scopes pulled), `after` of `GET /v1/device/github-events`
  and `after` of `GET /v1/scopes/{scope_id}/events`.
  The polls of one feed by one reader are one row and a counted `audit.repeat` per window, as identical reads are;
  every other parameter (`kinds`, `task`, `limit`, ...) stays part of the key, so another filter is another row.
  Since [ADR-3022](3022-what-the-hub-stops-keeping.md) `GET /v1/device/pull` leaves `kinds`, `limit`, `ref` and `heads` out as well: its row never named them, so another filter was a second row that said the same; its `task`, which the row names, stays part of the key.
  `before` of `GET /v1/scopes/{scope_id}/events` pages back through history (the web's newest page always names the
  same `before`) and stays part of the key: reading many history pages is many rows, as decision 8 of KOR-40 asks.
  The remaining trade-off, accepted by decision d for these three feeds: a forward catch-up through many pages with
  `after` or `cursor` in one window is now one row plus a count, not a row per page.
  This covers the runner's first sync through `GET /v1/device/pull` and its re-fetch of a wiped task's range
  (`agent_runner.queries.refetch`: up to 1000 pages with a moving `cursor` and the same `kinds` and `limit`).
  Before, every poll with a moved position was a key of its own and a row of its own (about 65 000
  `read.scope.events` rows of one workgroup on 13 and 14 December 2026, most of the hub's roughly one million audit
  rows a day).
  The row of a feed read never named its position (the query is in the key as a fingerprint only), so no reader of
  the audit loses a fact it could see: the row still says that this reader read this feed in that window.
- Addendum of 2026-12-27 (#3305): the name of an order is a position too.
  `GET /v1/me/subscriptions/summary`, `GET /v1/me/subscriptions/usage/hours` and `GET /v1/orgs/{org}/usage/hours` answer an order first and hand out its figures to the requests that name it (`order`, [ADR-2721](2721-read-the-course-from-prepared-rows-only.md) point 10, [ADR-2880](2880-the-token-use-per-hour-is-read-from-day-rows.md) point 9).
  Every order has a new name, so every one of them was a key of its own: a second row that said the same, whose commit the fetch waited for the disk with.
  They declare `order` as `read_cursor`: a fetch counts as a repeat of the read that left the order.
  The first row of a read is committed before its answer leaves as before, and every other parameter (the span, the course) stays part of the key.
- Amendment of 2026-12-28 (PR-3672, ADR-1191): the first answer of an ordered read waits for no disk, and no figure leaves before its read is on the disk.
  The first request of `GET /v1/me/subscriptions/summary`, `GET /v1/me/subscriptions/usage/hours`, `GET /v1/orgs/{org}/usage/hours` and, for an ordered span, `GET /v1/me/subscriptions/usage` committed its row with a commit that waited for the flush of the write-ahead log before its answer left.
  On a disk that stalls, that one wait put single requests far over 100 ms; ADR-2880 measured stalls of up to 2.9 s.
  That first answer names an order and holds no figure, so the durability this section asks for is not needed before it leaves; it is needed before the figures leave.
  The route says so for its request (`agent_hub.http.readlog.Deferred`): for an answer with status 200, for the `429 rate_limited` by which a page of the hours or an agent tool of the use that names no order is told to repeat its read, and for the status of a failure of the order's work (`orders.failed`).
  For these, the first row of the key commits with `synchronous_commit` off for its transaction only, as the nonce does (`agent_hub.http.nonces`).
  The answers of `GET /v1/me/subscriptions/usage` with the figures of a running window, which it reads in the request, commit as before.
  The request learns what only its row is (`agent_hub.http.readlog.Stored`: in the chain its `seq` and its `hash`, while it waits for its place its waiting `id`, its time and its actor), and a repeat learns that of its window's first row.
  The order counts the requests that left or shared it until their reads are recorded, and keeps these rows (`agent_hub.subscriptions.orders`).
  One thread of the orders, outside every request, finds all rows that wait for it in one transaction and commits that transaction with a record of its own and with `synchronous_commit` on (`orders._confirm_off`).
  That record gives the transaction an ID, so its commit writes a commit record and returns only once the log is on the disk up to there; every row the transaction found had committed before, so its commit lies earlier in the log and is on the disk too.
  Only then the thread marks these rows as durable, in memory.
  A request hands out the order's answer only once every read that left or shared it is recorded and each of its rows is so marked, which it reads from memory without a statement; until then it answers like an order being made, and the client asks again.
  So no figure leaves the hub before the row of the read that ordered it is on the disk, and no request waits for the disk: the thread's commit is the only wait, and it is the work moved out of the request path, whose status is the `working` of the order.
  No position in the log is compared: PostgreSQL may crash and recover while the hub lives on (a killed backend, a failover), and it then gives the position, the `seq` and the waiting `id` of a lost row to the next rows.
  Such a crash loses the rows that committed without waiting and were not on the disk yet, and everything committed after them.
  The hub's thread then does not find such a row and drops its order, whose answer therefore never leaves; the read log forgets the row's window (`ReadLog.forget`), and with it the repeats counted in that window, which it names in its log, so the next request leaves a new order with a read and a row of its own.
  The same holds for a fetch whose window is not open any more or never was, and for a page of the hours or an agent tool of the use that takes the answer of an order its request before left: each hands out the figures of an order whose reads are on the disk, so its own row commits without waiting too, as a fetch is otherwise only counted in memory.
  So do a repetition that is told to repeat its read again while the answer waits for the disk, and a request that takes the failure of an order's work.
  These reads leave and share no order (`orders.unordered`), and the same thread confirms their rows without an order: a lost one is forgotten by the read log as well, so a later `audit.repeat` row never names a position another row took.
  A failed transaction of the thread is tried again after half a second for every row recorded less than 300 seconds ago (`orders.PENDING_SECONDS`, the length of a window of the read log), also for a row whose order is no longer kept, so at most 600 times; a hub that stops tries none again.
  No request waits for any of this.
  Such rows have windows of their own, so a read of the same key that waits for the disk as before never counts as a repeat of a row that may not be on the disk yet.
  What changes: a crash of the database before the disk took such a row loses it, and it held no figure; the chain stays gapless, because the log is replayed in order up to its last record on the disk.
  A failed order holds no figure, so its failure leaves at once, to one request, which takes the order out of the kept ones in the same step (`orders.taking`): the next request, also one at the same time, leaves a new one.
  What holds as before: every read is recorded before its answer leaves, a failed record is `503 unavailable`, and a refusal (`400`, `403`, `404`) and every read of any other route commits and waits for the disk as before.
  The follow-up of PR-3672 (2026-12-28) added to this amendment, as written above: the ordered span of `GET /v1/me/subscriptions/usage` with the `429` of its agent tool, the read of the request that takes the failure of an order's work (`orders.failed`), the failure taken in one step (`orders.taking`), and the repeats `ReadLog.forget` drops with a window.
  PR-3797 (2026-12-28) added four rules.
  First, the `429 rate_limited` by which a page of the hours or an agent tool of the use that names no order is told to repeat its read answers a read the hub accepted and ordered figures for, so its row records the result `ok` and not `rejected` (`readlog.Deferred.accepted`).
  An order is durable only through such `ok` rows of its user, its route and its organization, and the figures never leave on the strength of a row that says `rejected`.
  The hub's own request limit and every refusal keep their result.
  Second, the transaction that writes the `audit.repeat` rows checks in itself that the first row of each window that committed without waiting is there (`readlog.present`, one statement by the primary keys for at most 200 rows).
  It does so on the sweep, for a window ended early beyond `max_keys` and in the final flush of a stop, in the chain or waiting for its place.
  The repeats of a first row that is not there are dropped and named in the log (`ReadLog._lost`), so no repeat row names a position another row took, also before the thread of the orders found the row missing.
  Third, a row that waits for that thread names its order by a weak reference and holds no answer, so the bounds of the kept answers bound the memory while confirming stalls; at most 1000 rows wait (`orders.PENDING_MOST`), and the order of a row beyond is dropped and never handed out.
  Fourth, a stop of the hub waits for the order being made also when it was dropped while it was made (`orders._MAKING`).
- Addendum of 2026-12-27 (pull request #3069, ADR-2032): the six session reads of the GitHub mirror (`GET /v1/device/github-mirror/...`) leave `right_age` out of the read key.
  It is the number of seconds since GitHub last answered the read to the operation's identity, so it differs in every call and names no other content.
  Every other parameter stays part of the key, also `after` and `page`: reading many pages is many rows, as section 3 asks.
- `GET /v1/stream` gets read rows: `read.stream` per opened stream (the organization) and `read.stream.terminal` per
  watched session (its terminal output).
  The route declaration allows `read_resource` on streaming `GET` routes; the
  rows are written when the stream is accepted, before the first frame; the watched set is fixed for the stream.
- Amendment of 2026-12-18 (task 01a28a00, pull request #1653, ADR-1191): a read never waits for a writer of the chain.
  The first row of a read key took the global audit lock (`AUDIT_LOCK`), which every writer of the chain holds until
  its commit; in production a `GET /v1/orgs/{org}/pulls/open-counts` waited 3558 ms for it in that one statement.
  The first row of a read (`read.*`) is now appended at once only when the lock is free
  (`agent_hub.audit.chain.try_append_audits`); while it is held, the prepared row - the same row, with the acting agent
  and the placement filled in and `at` the time of the read - is stored in `hub.audit_read_wait` in the read's own
  transaction, which commits before the answer leaves (`agent_hub.audit.readwait`).
  The read log's sweeper of every hub process tries every 5 s to append the waiting rows to the chain, in their order,
  at most 200 per pass and pass after pass while the lock stays free, and sets `chained_seq` once; these passes take
  the lock only when it is free at that moment, except the two background cases below that wait for it.
  The sweep's `audit.repeat` rows wait for the lock as they always did: background work, never a request.
  So a waiting row reaches the chain at the first sweep of any process that finds the lock free, which under lasting
  contention or a backlog can be many sweeps later; `reads_waiting` shows how long the oldest one has waited.
  What holds as before: no read leaves without a committed record (a failed store is `503`); the chain stays gapless
  and hash-linked, and every row in it is appended under the lock; the row is exactly the row the read would have
  appended; a repeat row's `first_seq` names the first row's place (the window ends only once it has one).
  What changes: under contention the row's place in the chain comes after rows of writers that committed meanwhile,
  so its `seq` order can differ from its `at` order by as long as the row waited, and between the answer and that
  pass the record is a committed row of `hub.audit_read_wait`, outside the hash chain.
  `GET /v1/orgs/{org}/audit/verify` names those rows (`reads_waiting`: how many wait and since when).
  At a stop the final flush waits for the lock, pass after pass, until every row that waited when its passes began is appended, as its repeat rows always waited for it;
  the repeats of a read whose row began to wait after that are named as lost in the hub's log (`unplaced`), never dropped silently.
  A sweep with more waiting windows than `MAX_KEYS` waits too, so the windows that wait stay bounded.
  A pass reads only the rows whose action its release knows and checks each again: a row of a known action whose form
  it does not accept is logged and stays waiting, and a row of an action it does not know (of a newer release before
  a rollback) is not read at all and stays waiting for a release that knows it, in `reads_waiting` but without a line
  in the log; neither holds up the rows after it, and nothing is marked for good.
  The write log's rows (`request.write`, `request.refused`) and the first rows of the reads a runner reports through
  its outbox are appended as before; an outbox read counts in a window whose first row waits, like in any other.
- Amendment of 2026-12-19 (task 01a28eb0, ADR-1191 sections 2, 3 and 6): nothing of the read log waits for the audit
  lock, and its repeat rows wait for their place like its first rows.
  It replaces the sentences of the amendment of 2026-12-18 by which the sweep's `audit.repeat` rows, the final flush
  of a stop and a sweep with more waiting windows than `MAX_KEYS` wait for the lock.
  The sweep appended its `audit.repeat` rows one by one in one transaction that waited for the lock in
  `pg_advisory_xact_lock` and then held it for every row; with the lock held 250 ms by another writer that statement
  waited 250.6 ms, a sweep took 527.9 ms, and a `PUT` that writes to the chain beside the sweep waited up to 205.3 ms.
  A wait for the lock cannot be both bounded and sure of its turn: a bounded wait loses its place in the queue each
  time it ends, and a try alone never finds the lock free while writers queue back to back (PostgreSQL hands a
  released advisory lock straight to a waiting transaction; Review 1 measured 0 of 102 tries in 5 s).
  So the read log's work no longer needs a turn at all.
  Every pass over the waiting rows and every batch of repeat rows takes the lock only with
  `pg_try_advisory_xact_lock`, which answers at once, and appends at most `readwait.BATCH` rows in one insert; there
  is no wait for the lock, no `lock_timeout` and no retry loop.
  A repeat row the sweep cannot append at once is stored in `hub.audit_read_wait` instead, in its order, with an
  insert that takes no lock (migration `20261219160000_audit_read_wait_repeat` admits `audit.repeat` there); its
  detail names `first_seq`, or `first_wait`, the `id` of a first row that waits too, which a pass turns into that
  row's `seq` when it appends the repeat row after it.
  So a window ends once its first row is recorded, in the chain or waiting, and a sweep leaves no ended window in
  memory; the windows in memory stay bounded by `MAX_KEYS` whatever the lock's queue does.
  A stop's final flush does the same for every window and ends at once: every repeat count is committed before the
  stop ends, also of a window whose first row waits, which until now was named lost (`unplaced`); only a window whose
  first row is still being written is named lost now.
  What holds as before: every row in the chain is appended under the lock, gapless and hash-linked, in the order the
  rows were stored; every repeat count is written once (a failed batch keeps its rows, a committed one is not written
  again).
  What the design cannot give: while writers keep the lock's queue from ever being empty, the waiting rows reach the
  chain only once it empties; they are committed and counted in `reads_waiting` meanwhile, and no request waits for
  them.
  A guaranteed turn without any wait would need every writer of the chain to give the read log one, outside the read
  log.
  Measured at the hub on a work VM: with four writers that keep the queue full (each waits about 25 ms), the read
  log's work and statements stay within 4 ms and the writers' waits are those of their own queue
  (`tests/platform/hub/core/test_read_log_wait.py`); figures beside the API writes are in `hub-call-inventory.md`
  (V51, V52).
- Proposed for the owner's decision, not decided (#1889, ADR-1191 V51), one route only: the audit rows of
  `PUT /v1/orgs/{org}/pull-overview` take the way of the read log's rows above.
  They are its own row `org.pull_overview`, written in the save's transaction (`agent_hub.audit.readwait.record`),
  and the write log's first row of a key of exactly that method and route template (`request.write`,
  `request.refused`, `readwait.deferrable_write`).
  Later changes of develop let further write routes take the same way (`readwait.ORDERED`, `readwait.ROUTES`); the
  sentence above that keeps the write log's rows appended as before stays true for every route outside those lists,
  and the check of `hub.audit_read_wait` and the passes admit no write row of such a route.
  What holds for these rows as for the reads: each is committed before the answer leaves, appended under the lock,
  gapless and hash-linked, counted in `reads_waiting` meanwhile, and the rows of one organization keep the order of
  their saves.
  What changes for them: while the lock is held their place in the chain comes after rows of writers that committed
  meanwhile, so their `seq` order can differ from their `at` order.
  The amendment of ADR-1516 section 2 for V51 states the same; the owner confirms or rejects it before the change is
  merged.
- Amendment of 2027-01-01 (#5331): the repeats of a read are counted per hour.
  The reads and their counts were the largest part of the new rows of `hub.audit`: a page that polls one route left two rows every 300 s.
  The window of an answered read (`read.*` with the result `ok`, over HTTP and from a runner's outbox) lasts `READ_COUNT_SECONDS` (3600 s); `window_s` of `audit.repeat` names the length.
  The windows of a refused read, `request.write`, `request.refused` and the accepted pieces keep `READ_WINDOW_SECONDS` (300 s).
  So do the windows of the reads whose first row commits without waiting for the disk, because `orders.PENDING_SECONDS` confirms such a row at most that long.
  What holds as before: the first read of a key and every read of another target or filter is a row of its own, committed before the answer leaves.
  A refused read has a key of its own, because the result is part of the key: the first refusal of a key is a row of its own, and identical refusals within 300 s are counted in one `audit.repeat` row.
  What changes: between the first row and the count the log does not say how often the same read was repeated.
  The hour is the length of the window, not a deadline of the count: the count is written by the first sweep after the window ended, and later when that write fails.
  A process that is killed loses the counts of its open windows, up to one hour of repeats.
  A stop writes the counts of all windows whose first row is stored.
  It loses the repeats of a window whose first row was still being written, and all counts when its last write fails; both are named in the log.
  More windows are open at the same time, still at most `MAX_KEYS`; beyond that the oldest ends early, found without a walk over the windows.

### 4. Events: the session's own output is summarised by a job
`event.append` stays one row per event for every kind except the high-volume session kinds `session.output`,
`session.terminal`, `session.tool`, `session.hook` and `session.file`: these are stored without a row of their own,
and the job `audit.event_batch` (`agent_hub.audit.eventbatch`, every 60 s) writes for the new ones of each scope one
row `event.append_batch` per session and author device (target the first event, detail `{scope, count,
first_scope_seq, last_scope_seq, ct_bytes}`).
The table `hub.event_audit_cover` (migration 0015) keeps per scope the
head up to which the job has looked; per scope the events commit in `scope_seq` order, so none is skipped or counted
twice, and a hub that stops only delays the rows.
The job takes the global audit lock only for its appends at the
end of a pass.
Whiteboard events keep their own row (the projection orders them by it).
The source limit of file
events (ADR-057) stays.
- Since rule E-46 the hub refuses `session.terminal` (`kind_not_allowed`), and the job no longer summarises it: it is
  not in `BATCHED_KINDS` (`src/agent_hub/storage/terminal.py`, ADR-111 section 2).
- Addendum of 2026-12-12 (task 01a2699c): `platform.read` joins the summarised kinds.
  The event records a session's
  read of the platform, which the runner audits already as `read.session.<tool>` (03-api.md section 10); its own
  `event.append` row was a second audit row of the same read (about 16 % of the `event.append` rows of the production
  hub's busiest workgroup on 2026-12-11).
  Every other kind keeps its own row.
- Addendum of 2026-12-15 (owner decision e of [the measurement of 2026-12-12](../measurements/hub-db-size-2026-12-12.md), taken on 2026-12-15): `workvm.run`, `workvm.state`,
  `operation.params` and `operation.result` join the summarised kinds.
  These are the device's records of its work VMs and of the operations it carries out; their `event.append` rows
  repeated only the event's metadata (kind, scope, position, size), which the stored event holds as well.
  The measurement of 2026-12-12 found them to be most of the 157,000 `event.append` rows of the workgroup DFX on that
  day.
  In the 24 hours before 2026-12-15, measured on the production hub, they were 207,341 rows, about 94 % of all
  `event.append` rows: 112,327 `workvm.run`, 40,933 `operation.params`, 40,827 `operation.result` and
  13,254 `workvm.state`.
  The records of an operation name the operation's task and session, so the job counts them in the row of that
  session and author device.
  Only an operation without a session is counted in a row with the session empty, and the task empty when it names
  none.
  Every other kind keeps its own row.
- Amendment of 2027-01-01 (#5339): an operation leaves one audit row instead of three.
  Before, a finished operation left `operation.accepted`, `operation.executing` and `operation.succeeded` (or `failed`, `expired`).
  The three rows repeated the same operation, type, identity and person; only the action and the time differed.
  - The one row is the row of its end.
    Its detail names `accepted_at` and `started_at`, so the row alone shows when the operation was accepted, started and ended.
    `accepted_at` and `started_at` are null where that step never happened.
  - The hub writes no `operation.executing` any more.
  - It writes `operation.accepted` only when the decision keeps more than the operation itself: what the check of a record decided, the digest and the outcome of a to-do's work, or the end of a review comment.
    A repetition of the registration is answered from that row (`agent_hub.operations.register.REPLAY_AUDIT`).
    An accepted operation without such a row passed the local check and decided nothing else.
  - The registration of an accepted operation without a row of its own declares its audit deferred (section 1), so the pipeline adds no `request.write` in its place.
  - A refusal (`rejected`, `denied`) and a `duplicate` leave their row at the decision, as before: it is their end.
  - An operation that is still open has no audit row yet.
    Its steps stand in `hub.operation_transition` from the first one on, each with its time and the reporting device, and `hub.operation` holds `decided_at`, `started_at` and `finished_at`.
  - Rows written before stay.
    The hash chain links each row to the one before it, whatever its action, so fewer rows leave it whole.

### 5. Blocked attempts of sessions
Hook denials are audited (`hook.denied`, unchanged).
Blocks of the second layer (sandbox) are not observable as such
in the guest without kernel audit support (Landlock logging needs a newer kernel than the golden's 6.8); a tool call
that failed (`PostToolUseFailure`) is journaled and appears in the task history.
Recorded as a residual risk.

### 6. Addendum of 2026-12-15: removal with a new anchor („Löschen mit neuem Ankerpunkt“)
- Owner decision of 2026-12-15, verbatim: „Audit: Die Zeilen read.device.pull sowie read.session.get_operation und
  read.session.get_subagent_result aus der Zeit vor den Fixes #1128 und #1019 werden gelöscht, und der Hub setzt danach
  einen signierten Ankerpunkt (neuer Checkpoint mit hub key), ab dem der Befehl audit verify die Kette wieder lückenlos
  prüft; davor gilt die Kette ausdrücklich als nur bis zum Anker beweisbar.“
  Expected gain about 3 GB of `hub.audit`.
- It is a deviation from §3 and from the constraint that the chain stays one gapless sequence, for exactly these rows,
  once.
  Each row's hash covers the hash of the row before, so removing rows breaks the plain verification of every later
  row, and the hourly signed heads attest a head, they do not stand in for removed rows; the signed anchor below is the
  replacement of the chain that the owner decided.
- **Which rows**: `read.session.get_operation` and `read.session.get_subagent_result` written before
  2026-12-14T07:04:42Z, `read.device.pull` written before 2026-12-14T23:32:57Z - the times the releases #1047 (with
  #1019) and #1152 (with #1128) reached `main`, which production follows.
  On the production hub the fixed code wrote no such row before its release, so there no row of the fixed code goes;
  rows written after the cut-off stay, also of these actions.
  The removal runs on the production hub only; DEV and STG do not run it.
  There the fixes arrived earlier with `develop` (#1019 at 2026-12-12T14:31:47Z, #1128 at 2026-12-14T12:54:26Z), so the
  same times would also take rows the fixed code wrote, which the owner's decision does not cover.
  `agent-hub audit prune-reads --apply` refuses a hub whose public URL is not production's (the environment of
  `agent_hub.features.environment_of`, ADR-758) and removes nothing there.
  The times are fixed in the code (`agent_hub.audit.anchor.REMOVABLE`) and in the database
  (`hub.refuse_audit_change()`, migration `20261215135608_audit_anchor`): the operator chooses no date.
- **How**: `agent-hub audit prune-reads` (`agent_hub.audit.prune`), a dry run by default; `--apply` as the owner role,
  in one transaction: it verifies the whole chain while it reads it (a chain that does not verify is refused, nothing is
  removed), removes the rows through `hub.prune_audit_reads` and writes the anchor.
  The removal and the anchor commit together or not at all; the hub keeps running and appending meanwhile.
- **What the database enforces** (`hub.refuse_audit_change()`, the row trigger `audit_no_change` of `hub.audit`,
  migration `20261215135608_audit_anchor`; every other append-only table keeps `hub.refuse_change()`): a DELETE of a row of
  `hub.audit` passes only while the transaction-local setting `hub.prune` is `audit.legacy_reads`, only for a row of the
  three actions written before its cut-off, and only while `hub.audit_anchor` holds no row; every other change of a row
  of `hub.audit` or `hub.audit_anchor` is refused, by every role, also with the setting set.
  `hub.prune_audit_reads` sets that setting for its own DELETE only and refuses to run once the anchor exists.
  The writer has no DELETE right on `hub.audit` and may only read `hub.audit_anchor`; the setting itself can be set by
  any session, so the remaining trust is in the owner role, which owns the tables and could switch their triggers off
  as before this addendum.
- **Reading during the run**: every single statement of a reader sees the chain before or after the removal.
  The verification reads head, anchor, chain and checkpoint in one `REPEATABLE READ, READ ONLY` snapshot
  (`agent_hub.audit.query.verify`), so it checks either the chain before the removal or the chain after it with its
  anchor, never the gaps without the anchor; the export reads in one such snapshot as well.
- **The anchor** (`hub.audit_anchor`, at most one row): the head of the chain when the rows went (its `seq` and hash;
  that row stays), the number of kept rows up to it and the SHA-256 digest of their `seq` and hash in order, the number
  and the first and last `seq` of the removed rows and the two cut-offs, signed with the hub key (text
  `agent-audit-anchor-v1`, `agent_hub.audit.anchor`).
- **Verification** (the full check of `agent-hub audit verify` and the restore check): from the anchor on
  every hash and link is verified without a gap, starting at the anchor's hash, as before; any change fails.
  Up to the anchor every kept row carries its recomputed hash, links to its predecessor where that row is kept, a gap
  lies only in the removed range, and the kept rows are exactly those the anchor sealed (number, digest, the anchor's row
  last; kept and removed rows make up every `seq` up to it).
  That proves that no kept row changed or went missing since the anchor was signed; before the anchor the chain is
  provable only up to the anchor, which the answer states (`proof` `from_anchor` with the `anchor`; a line on stderr of
  the command) - neither a silent pass nor a failure.
  An anchor whose signature does not verify under the hub key fails the verification.
  A checkpoint whose row was removed verifies by its signature alone.
- **The stored verification** (`GET /v1/orgs/{org}/audit/verify`, the job `audit.verify` of ADR-1191,
  `agent_hub.audit.verification`): both cursors of the job start at the anchor's `seq` and hash, so the job verifies the
  chain from the anchor on without a gap and never reaches a removed row; the rows up to the anchor are checked only by
  the full check above.
  A cursor that stood before the anchor when the removal committed starts again at it in the job's next step, with a
  finding at or before the anchor cleared; the removal holds the job's lock `VERIFY_LOCK` for its whole transaction, so
  no step runs while rows go.
  The answer reads the anchor in the same snapshot as the stored state and names it (`proof` `from_anchor`, `anchor`);
  `ok` needs its signature under the hub key, an anchor that does not verify makes `state` `broken`, and a newest
  checkpoint whose row was removed holds by its signature alone.
- The space returns to the file system with `agent-hub storage-reclaim --table audit`; runbook
  [hub-storage](../runbooks/hub-storage.md) section 9 is the operator's step.
- No audit row records the run: the anchor itself is the signed record of it (like the other cleanups of ADR-111, which
  write none either).

## Measurements
The same E2E scenarios before and after this decision (decisions `KOR-40.md`, section Measurements): the rows of
the chain per action, taken from the hub database of each run.

## Consequences
- A route can no longer write without leaving a row, and a refusal can no longer vanish in a rollback; the class of
  error is closed by the pipeline and guarded by the completeness test.
- The chain records actions and access, not traffic: repeated identical reads and the streaming output of a session
  are counted, not listed one by one, without a gap in the chain.
- New audit actions: `request.refused`, `request.write`, `audit.repeat`, `read.stream`, `read.stream.terminal`,
  `event.append_batch`, `settings.put`, `auth.passkey_bundle`, `wrap.put`, `agent.pairing`; `auth.recovery` gets the step
  `rotate_begin`.
  An old web or agent tool reads them as unknown actions (the audit list shows the action name).
- The rollout order is hub first; runners and the web need no change for the audit.
- Since the addendum of 2026-12-15 (§6) the chain of a hub that ran `agent-hub audit prune-reads --apply` is proven
  without a gap from its signed anchor on and before it only up to the anchor.
