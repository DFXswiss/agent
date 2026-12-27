# ADR-1300: No cold platform log check and no long full collection inside a hub request

Status: Accepted (2026-12-15); the repair of two existing violations of [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md), decided as such by the owner on 2026-12-15 ([ADR-1164](1164-ai-value-overview.md), Consequences).

- [KONZEPT](../KONZEPT.md): [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: A hub request no longer verifies the whole platform log, and a full collection of the hub process no longer walks the objects of its start.
  The hub verifies the stored platform log once before it serves, keeps the verified state per process at its newest heads, and verifies only the entries after the newest kept state when the head moved, each with every check of the whole verification.
  The served hub freezes the objects its start built (`gc.freeze`) right before it serves.

Amended 2026-12-27 by #3155: the lifespan of the hub verifies the stored membership logs of the organizations as well (`warm_org_logs`), right after the platform log and before the hub serves.
The longest logs come first, the step ends after 5 seconds, also within a log, and at most 5,000 organizations are read.
Its statements wait at most 10 ms for a lock and run at most 90 ms each.
Its memory is counted, the texts of a log before one is read and its states entry by entry, and a log that takes it over 200 MiB (`WARM_BYTES`) is given up.
It does not run when the platform log was not verified.
No failure stops the start.

Amended 2026-12-27 by #3197: the start checks the length of every entry of a log and of its head in the database before it reads one, because decoding a text that is no well-formed entry can take about 25 times its length.
A log with an entry over 64 KiB (`WARM_ENTRY_BYTES`) is left out as well.
A log the start left out by one of its limits or by an error is verified outside the requests, once a request needs it (`LaterLogs`).
That request, and every other one that needs the log before it is verified, is refused with `503 unavailable` and `Retry-After: 1`, as the hub refuses other answers it is still preparing.
Work that is no request, such as a job, verifies the log itself.
Its statements wait at most 50 ms for a lock and run at most 5 seconds each (`LATER_LIMITS`), so a lock never holds the stop of the hub up.
A log found there not to verify, or to hold an entry longer than the hub can have stored, is refused without reading it again, until its head changes or the hub starts again.
A step that spends a person's single-use confirmation is refused before it spends it while a log of the person's organizations is left to verify, unless reading that log failed three times (`LATER_TRIES`).

(Numbered after its pull request, `adr/README.md`.)

## Context

ADR-1191 holds every single hub request to 100 ms, measured from the hand-over of the request line and the headers to the application to the last byte handed to the transport.
The measurements of ADR-1164 found two causes of single requests above the bound that every route shares, and the owner decided that they are existing violations of `develop`, to be repaired in a pull request of their own.

The first is the cold platform log check.
`agent_hub.orgs.logs.platform_state`, which about 29 places of `src/agent_hub` call, verified the whole stored platform log whenever its cache had no state at exactly the stored head: in the first request after a hub start and in the first request after every new platform log entry.
`POST /v1/platform/log` verified the whole log as well whenever its own cache (`agent_hub.platform.log.CACHE`) missed, and filled only that cache, not the one the readers use.
The cost grew with the length of the log, not with the work of the request.

The second is the full collection of the hub process.
The collector walks every object of its oldest generation in a full collection, and about 190 000 objects of that generation were built by the start: modules, routes, models and their validators, registries.
Each full collection took 25 to 55 ms and ran inside whichever request allocated at that moment, every two seconds or so under load.

## Decision

1. `platform_state` keeps the verified states of the newest heads per process (`PlatformStates`, at most four).
   A request whose stored head is kept takes that state.
   A request whose stored head is further on reads only the stored entries after the newest kept state before it and verifies each on top of the state before it with `agent_hub.log.platform.apply_platform`: P1 to P4 and every type rule, the same checks the whole verification makes.
   The first of them must name the kept head as `prev`, so the hash chain fixes the verified prefix, and the result is the state of the stored log.
   When the entries do not extend a kept state (another database, a rolled-back append) or the result does not end at the stored head, the whole stored log is verified as before, and a log that does not verify raises `StoredLogInvalid` (`503 unavailable`) as before.
   New is the check of the stored head: the hash column of the newest stored row must equal the hash of the entry that ends the verified log, else `platform_state` raises `StoredLogInvalid` as well; on `develop` such a row was accepted.
   A stored entry whose text is no JSON, or nested deeper than the decoder goes, does not verify (`header_invalid`), in both paths; a JSON value that is no well-formed entry is refused by the format check of `apply_platform` before anything else reads it.
2. The lifespan of the hub verifies the stored platform log once before the hub serves (`warm_platform_state`).
   A log that does not verify, an entry that cannot be decoded included, is left to the requests, which answer `503 unavailable` as before.
   Any other error of this step (a database that cannot be read at that moment) is logged and never stops the start; the first request that needs the state then verifies the log, as before this step existed.
3. `POST /v1/platform/log` verifies its batch on top of the same kept state, and keeps the state after the batch once its transaction committed.
   The second cache of the platform log (`agent_hub.platform.log.CACHE`, `load` and `state`) is removed; its two other readers use `platform_state`.
4. The served hub (`agent_hub.cli.build_server`, `create_app(freeze_heap=True)`) collects once and freezes every object of its start right before it serves (`agent_hub.app.freeze_start_heap`).
   A full collection then walks only what the hub allocated while it served.
   The apps of the test suites do not freeze, so a test process does not keep the objects of every app it started.

What stays the same:

- Nothing unverified is trusted: every entry that changes a state was verified with every check against the configured root key, on top of a state that was itself verified, and a hit needs the stored head to equal a kept head exactly.
- No state can differ from the database: each call reads the stored head first, as before, and a kept state is used only for exactly that head or as the base the stored entries after it must extend.
- `org_operator_subscriptions` is still read from the verified log, not from a projection (ADR-079).
- Several hub processes each keep their own states: a process that sees a new head verifies only the entries it has not verified yet, at a cost per new entry.

## Measurement

Measured as ADR-1191 section 2 defines it, with an outermost ASGI layer in a measuring copy of the hub (not committed): from uvicorn's call of the application to the return of the `send` of the last body message.
The data set is the volume data set of `scripts/hub_test_volume.py` (1 004 platform log entries, 194 412 events, 143 592 audit rows, 5 000 tasks, 1 271 808 rows of `hub.subscription_usage`), after `VACUUM ANALYZE`, restored from the same template before each measurement, in a work VM with 4 CPUs and PostgreSQL 16.
Beside the hub ran a probe of pure CPU work every 10 ms and a probe that writes 4 KiB with `fsync` every 20 ms, and the hub logged every collection of generations 1 and 2 through `gc.callbacks`; nothing ran with `nice`.
The requests were signed requests of a browser session of the volume organization's founder, one after another.
"Before" is `develop` at `787c19ee`, "after" the head of this change.

The first request after a hub start and the first after a new platform log entry, three times each, in ms:

- `GET /v1/orgs/{org}/costs/value`: after a start 129.9 to 142.7 before, 26.0 to 28.6 after; after a new entry 113.7 to 124.5 before, 20.1 to 23.0 after; the request right after a start 25.1 to 29.7 before and 19.6 to 21.9 after.
- `GET /v1/me/invitees`: after a start 113.8 to 130.2 before, 19.5 to 25.1 after; after a new entry 100.5 to 115.0 before, 6.1 to 6.9 after.
- `GET /v1/me/subscriptions`: after a start 292.5 to 313.3 before, 180.8 to 182.4 after; after a new entry 284.6 to 348.1 before, 179.9 to 199.6 after.
- `POST /v1/platform/log` with one entry, right after a start: 98.4 to 171.1 before (one of them in a stall of the disk, the `fsync` probe at 79.5 ms), 8.7 to 14.6 after.

1 000 requests of each route after five that are not counted, in ms (minimum, median, 99th percentile, maximum):

- `GET /v1/orgs/{org}/costs/value?period=30d&tasks=all`: 27.1, 32.0, 63.1, 68.5 before; 25.9, 30.9, 46.9, 66.0 after.
- `GET /v1/orgs/{org}/session-starts`: 26.7, 31.2, 59.1, 78.8 before; 27.0, 31.3, 47.4, 50.9 after.
- `GET /v1/workgroups/{wg}/tasks?limit=50`: 11.3, 15.1, 22.5, 52.6 before; 10.6, 15.3, 23.4, 27.2 after.
- Full collections during these three runs: 21, 13 and 2 before, of 25.2 to 42.4 ms (medians 29.4, 29.7 and 32.7); 30, 22 and 8 after, of 0.6 to 1.6 ms (medians 0.8, 0.8 and 0.7).

No request of these 3 000 was above 100 ms, before or after.
Before, a full collection added 25 to 42 ms to the request it fell into, so a request of these routes passed 100 ms whenever such a collection met a slow moment of the VM, as ADR-1164 recorded for its routes.
A measurement of 400 requests per route before, with a diagnostic thread that counted the objects of each generation every 12 s, took 118.7 ms for one `GET /v1/orgs/{org}/session-starts` with a full collection of 55.8 ms inside it.
After, a full collection adds at most 1.6 ms.

Measured with the cold platform log check repaired and nothing frozen, the full collections were as long as before (26.0 to 50.7 ms) and the first requests after a start or a new entry as short as after (`GET /v1/orgs/{org}/costs/value` 40.7 to 43.9 ms after a start).

## Consequences

- A request never verifies the whole platform log while the stored entries extend a kept state; at a new head it verifies only the new entries.
- A full collection of the served hub walks what the hub allocated while it served; the objects of its start stay in memory for the life of the process, as they did.
- `GET /v1/me/subscriptions` stays above the bound at this volume, at 180 to 200 ms for every request, after a start as well as later, with no collection of generation 2 inside it: a violation of its own, not one of the two causes, left to a pull request of its own.
- The first request of each measurement after the database was created again from its template took about 1 to 1.9 s for `GET /v1/me/subscriptions`, before and after; the same request after a later hub start on the same database did not, so it is the cold cache of the new database, not the start of the hub.
