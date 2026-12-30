# USAGE-PARTS – contract changes (each request of a merged usage item keeps its time)

ADR-027 section 3 (additive).

- `outbox/objects.json`, `body_usage`: the optional `parts`, 2 to 100 of `{at, delta}`: the requests `delta` adds up.
  A request on a subscription is free while that subscription serves its owner's own sessions, and the owner may change that between two requests of one item.
  The hub judges each part by the use at its `at` and charges the rest; without `parts` it judges the whole item by its `at`, as before.
  The runner names them where a subscription record served the requests and `access_origin` is `operator` or `platform`.
  The parts are exactly the item: each counter adds up to the one of `delta` (at most 2^53 - 1), and `at` is the one of the last part.
  No schema can say that, so the hub checks it and refuses another item (`request_invalid`), which counts nothing.
- A hub from before the change refuses an item with `parts`, for example after a way back of the hub.
  The runner then sends it once more, as a new item and without them.
- `api/device-state.response.json`: `subscriptions.usage_parts`, the constant true, sent by every hub of the change; absent from an older hub, and the runner then leaves `parts` out.
- The runner version rises by the raise file `runner_raises/PR-4436.json` of both packages (kind `rule`); the minimum runner version stays.
- Fixtures: `fixtures/outbox/usage/valid/parts.json`, `invalid/parts-single.json`, `invalid/parts-null.json`, `invalid/parts-without-time.json`,
  `fixtures/api/device-state.response/valid/subscriptions-usage-parts.json`, `invalid/subscriptions-usage-parts-false.json`.
