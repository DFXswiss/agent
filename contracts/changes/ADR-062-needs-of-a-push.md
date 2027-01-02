# A push names what its items need (ADR-062 section 3, 2027-01-01)

The decision is [ADR-062](../../docs/platform/adr/062-prepaid-credit-and-usage-billing.md), section 3.

ADR-027 section 2 (additive, behind the billing interface version).
A hub that goes back to a version from before [`ticks`](ADR-062-ticks-of-a-runtime-item.md) refused a combined `runtime` item alone, with a receipt.
When that answer was lost, the same item was answered `replayed`, which an item that was charged is answered as well.
The runner could not tell the two apart, and the runtime of the item was never charged.
From now on such a hub refuses the whole push, and no receipt of the item exists.

## Added

- Contract: `api/device-outbox.request.json`
  - Added: `needs`, optional, never null: what a hub must take to read the items: `ticks`, and since pull request #5789 also `cache`, the prompt cache measurement of a `usage` item ([CACHE-LIFETIME](CACHE-LIFETIME.md)).
- No other field changes, and `needs` is no part of an item: the same item with and without it is the same item.

## Hub

- `agent_hub.outbox.bodies.OutboxRequest.needs`.
- A name the hub does not know refuses the push with `400 request_invalid`, before anything is stored.
  A hub from before the field refuses it in the same way, because its request model takes no unknown field.

## Runner

- `agent_runner.sync.push` names `ticks` on a push that holds a combined `runtime` item.
- After a `400 request_invalid` to such a push it asks for the hub's position (`GET /v1/device/state`).
  - A combined item at or below the position was stored by the hub that took it: the hub only compares it.
    The item goes without `needs`, alone with a second item under `origin_seq` 2^53 − 1, the highest of the contract, so every hub refuses the push and stores nothing of it.
    `409 origin_seq_gap` names the hub's position in `detail.expected`: above the item it is the answer `replayed`, otherwise the hub was restored and the item goes with `needs` again.
  - A combined item above it is divided (`agent_runner.sync.outbox.divide`): its first measurement goes under its number, and the others follow as new items once the hub acknowledged the first, so no other item changes its number.
  - When the hub holds another body under that number (`409 origin_seq_conflict`), a push still under way stored the combined item after all: the item gets its combined body back, and the runner asks by comparisons as above which body the hub has; nothing follows once that is the combined one.
  - A push ends at a divided item, and nothing behind it goes before its answer.
    The hub deletes a receipt after an hour, except the one at its position, so `replayed` for the first measurement counts only together with the position in the same answer (`acked_through`).
    At the item, the hub has the first measurement and the others follow; beyond it, the hub has the combined item and nothing follows.

## Compatibility

- An older runner with this hub: it sends no `needs`, and its items are taken as before.
- A runner that goes back to a version from before `needs` while an item is divided: it sends the first measurement and knows nothing of the others, so those stay uncharged.
  An item is divided only from the refusal of an older hub to the acknowledgement of its first measurement; nothing is charged twice.
- This runner with a hub that takes `ticks` but not `needs`, a state between two changes that was never released: it refuses the push and has no receipt, so the runner sends the measurements alone.
- Hub and runner may be updated in any order.
