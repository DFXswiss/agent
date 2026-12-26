# LOKI-PENDING – a log query is accepted and its answer fetched

The decisions are [ADR-1191](../../docs/platform/adr/1191-every-hub-api-call-answers-within-100-ms.md), sections 4 and 5, and [ADR-775](../../docs/platform/adr/775-production-logs-through-the-hub.md), section 4.

ADR-027 section 2 (additive, behind a device feature).
The hub asked the log store inside `POST /v1/device/loki/query` and answered with its result, so the request waited up to 20 s for another system.

## Added

- Contract: `api/device-loki-query.response.json`
  - Added: `{outcome: "pending"}`: the attempt is admitted and its query runs; the device asks again with the same body until it gets `ok` or `failed`.
  - Only to a device whose runner announced the feature `loki.pending`: an older runner ends the operation at an outcome it does not know.
- Device feature: `loki.pending` (`agent_runner.sync.ws.FEATURES`, `agent_hub.device.features.LOKI_PENDING`).

## Hub

- `agent_hub.loki.pending` runs the admitted query after the request and holds its answer in the memory of the process, until the device took it, at most 60 s after the query ended.
- The answer is handed out once.
  A later request of the same attempt is refused as one that ran already (`upstream_error`, retryable), also after a restart of the hub.
- The check before a result is relayed runs in the request that hands it out.
  It covers the operation, its session, its task, the workgroup's release and the access of the task's sessions; a result that would no longer be admitted is withheld (`rights_denied`).
- A process holds at most 64 accepted queries; without a free place the admission is `limit_exceeded`, retryable.
- The asks for an answer are audited as unchanged writes (windowed `request.write`).
- A hub that stops in order ends its running queries first, and each one records its outcome.

## Runner

- `loki.executors.query` asks again every 0.25 s, at most 40 s with the ask under way, then the attempt ends `timeout`, retryable (`hub_unreachable` when the hub answered no further ask).

## Fixtures

- `api/device-loki-query.response/valid/pending.json` and `invalid/pending-with-result.json`.

## Compatibility

- An older runner with this hub: it announces no `loki.pending`, so its request waits for the log store as before.
- This runner with an older hub: the hub answers `ok` or `failed` at once.
- The bound of the announcement: a fully configured central executor announces 57 tokens, below the 60 this hub keeps.
