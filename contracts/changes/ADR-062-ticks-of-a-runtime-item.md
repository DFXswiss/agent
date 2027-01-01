# A combined `runtime` item keeps its ticks (ADR-062 section 3, 2026-12-31)

The decision is [ADR-062](../../docs/platform/adr/062-prepaid-credit-and-usage-billing.md), section 3.

ADR-027 section 2 (additive, behind the billing interface version).
The runner measures every 5 seconds and combines consecutive measurements into one item of about 120 seconds ([ADR-062-combined-runtime-items.md](ADR-062-combined-runtime-items.md)).
The combined item held only the sums, so the hub divided it in proportion where a price begins or a Mac's minimum ends, and rounded its amount once.
Both could differ from what one item per measurement costs.
From now on the item keeps each measurement, and the hub charges it as if each had come alone.

## Added

- Contract: `outbox/objects.json` `body_runtime`, both variants
  - Added: `ticks`, optional, never null: 2 to 1000 measurements `[length, share]` in milliseconds, one after the other from `from` to `to`.
  - The lengths add up to `to - from`, the shares to `runtime_ms`, and no share is longer than its length.
    The schema cannot say these three rules; the hub refuses an item that breaks one with `request_invalid`.
- Contract: `api/device-state.response.json`, section `billing`: `api` 5 means the hub takes `ticks`.
- Fixtures: `outbox/runtime` `valid/ticks.json`, `valid/ticks-mac.json`, `invalid/ticks-null.json`, `invalid/ticks-one.json`, `invalid/ticks-share-zero.json` and `invalid/ticks-three-numbers.json`.

## Hub

- `agent_hub.outbox.bodies.RuntimeBody.ticks` and `agent_hub.billing.ticks`.
- `agent_hub.billing.device_state.API` is 5.
- `agent_hub.billing.outbox.book_runtime` and `agent_hub.billing.mac.charged_as_booking` divide, charge and round per tick, and add the amounts up per price list version.
- `agent_hub.consumption.outbox` divides per tick where a market price begins.

## Runner

- `agent_runner.billing.meter` keeps the ticks of an item in `runner.billing_item` and writes them while `billing.state.ticks` holds (`billing.api >= 5`).
- Towards an older hub it combines nothing: it writes one item per measurement, and divides what it had combined before into its measurements.

## Compatibility

- An older runner with this hub: its items carry no `ticks`, so each is one measurement and is charged as before.
- This runner with an older hub: the hub's `billing.api` is 4 or lower, so the runner sends no `ticks` (an older hub refuses the field) and no combined item, but an item per measurement as before the items were combined.
- A hub that goes back to an older version while combined items wait in the outbox: it refuses the push that holds them as a whole, and the runner sends an item per measurement instead ([ADR-062-needs-of-a-push.md](ADR-062-needs-of-a-push.md)).
  A combined item that a hub with `ticks` refuses alone with `request_invalid` charges nothing, and the runner sends what it measured again as new items, one per measurement (`agent_runner.sync.resync.as_before`).
- An item kept in `runner.billing_item` without `ticks`, by a runner between the two changes: it is written as it is and continued by none; the hub charges it as one measurement.
- Hub and runner may be updated in any order; the number of items falls once both are.
