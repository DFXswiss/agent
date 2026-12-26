# MAC-BOOKING-RUNTIME – a runtime item of a booked Mac names its booking

The decision is [ADR-1106](../../docs/platform/adr/1106-whole-mac-mini-booked-24-hours-per-workgroup.md), sections 2 and 4.

ADR-027 section 2 (additive, behind the billing interface version).
A member's booking has no operation that reports its start: the first runtime item of a Mac of the workgroup from the booking's device started it, and the minimum period covered every Mac item of the workgroup on that device.
A task or session Mac of the same workgroup on the same device (ADR-325) could therefore start a member's booking whose box was not ready yet, and its runtime was covered by the booking's minimum instead of being charged.
From now on the runner marks every Mac item it meters towards a hub of `billing.api >= 4` and names the booking on the items of the booked Mac, and the hub matches on that name.
The match is decided per item, not per device: an item keeps the rules of the runner and the interface version it was metered under, whenever it is pushed.

## Added

- Contract: `outbox/objects.json` `body_runtime`
  - Added: `names_booking`, optional, only `true` and only with `vm_kind` `mac`: the item was metered under `billing.api >= 4`, so it names its booking or belongs to none.
  - Added: `booking_id`, optional, only with `vm_kind` `mac` and `names_booking`: the booking whose Mac the item measures.
  - Both absent from an older runner and from an item metered before the runner read `billing.api` 4; never null.
- Contract: `api/device-state.response.json`, section `billing`: `api` 4 means the hub takes `names_booking` and `booking_id`.
- Fixtures: `outbox/runtime` `valid/booked-mac.json`, `valid/mac-of-no-booking.json` and `invalid/names-booking-false.json`.
- Tightened by #2796: `body_runtime` says the two rules itself, as two variants by `vm_kind` (`oneOf`), since the keyword list of the contracts has no `if`/`then` or `dependentRequired`: an item of `session`, `work` or `ci` names neither field, and an item of `mac` may carry `names_booking`, and `booking_id` only together with it.
  The last rule is an `anyOf` of "no property named `booking_id`" and "a property named `names_booking`", said with `propertyNames`, because Ajv strict mode refuses a `required` of a property its own schema does not define.
  The fixtures `invalid/booking-id-without-names-booking.json`, `invalid/names-booking-not-mac.json` and `invalid/booking-id-not-mac.json` are refused by the contract now, as the hub refused them before.

## Hub

- `agent_hub.outbox.bodies.RuntimeBody.names_booking` and `booking_id`; either on an item of another kind, and a `booking_id` without `names_booking`, is refused `request_invalid`.
- `agent_hub.billing.device_state.API` is 4.
- `agent_hub.billing.mac.booking_of`: an item with `names_booking` belongs only to the booking it names, and one that names none belongs to no booking; an item without the mark is matched by workgroup and device as before.
- `agent_hub.billing.mac.uncovered_ms` covers an item by the minimum period only of that booking.
- `agent_hub.macbooking.outbox.mac_runtime` starts a member's booking only with an item that names it, or with an unmarked item of a Mac of the workgroup on the booking's device.
  It reads the booking without a lock first, and takes the audit lock and then the booking's row only for an item that starts one (the lock order of `agent_hub.macbooking.store`).

## Runner

- `agent_runner.mac.billing_vms` reads `runner.mac.booking_id` into `MeteredVm.booking_id`.
- `agent_runner.billing.meter` writes `names_booking` on every Mac item and `booking_id` on the item of a booked Mac while `billing.state.bookings` holds (`billing.api >= 4`) at metering time.

## Compatibility

- An older runner with this hub: its items carry no `names_booking`, so the hub matches them by workgroup and device as before; its bookings are neither charged twice nor left uncharged.
- An item metered before the runner's update, or while the desired state still said `billing.api` 3, and pushed after it: it carries no `names_booking`, so the hub matches it by workgroup and device as before and covers it by the booking's minimum; it is never charged as a Mac of no booking.
- This runner with an older hub: the hub's `billing.api` is 3, so the runner writes neither field (an older hub refuses them), and the hub matches as before.
- While the switch `mac_booking` is off no booking exists, and nothing changes in any order of release.
- No device feature: nothing on the hub depends on what the device announces, so the announcement keeps its bound (contracts/changes/MAC-BOOKING-REFUSED.md, section Compatibility).
