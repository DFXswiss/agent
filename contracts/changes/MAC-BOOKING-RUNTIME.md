# MAC-BOOKING-RUNTIME – a runtime item of a booked Mac names its booking

The decision is [ADR-1106](../../docs/platform/adr/1106-whole-mac-mini-booked-24-hours-per-workgroup.md), sections 2 and 4.

ADR-027 section 2 (additive, behind the billing interface version and a device feature).
A member's booking has no operation that reports its start: the first runtime item of a Mac of the workgroup from the booking's device started it, and the minimum period covered every Mac item of the workgroup on that device.
A task or session Mac of the same workgroup on the same device (ADR-325) could therefore start a member's booking whose box was not ready yet, and its runtime was covered by the booking's minimum instead of being charged.
From now on the runner names the booking on the items of the booked Mac, and the hub matches on that name.

## Added

- Contract: `outbox/objects.json` `body_runtime`
  - Added: `booking_id`, optional, only with `vm_kind` `mac`: the booking whose Mac the item measures.
  - Absent for a Mac of no booking and from an older runner; never null.
- Contract: `api/device-state.response.json`, section `billing`: `api` 4 means the hub takes `booking_id`.
- Device feature: `mac.booking_runtime` (`agent_runner.sync.ws.FEATURES`, `agent_hub.device.features.MAC_BOOKING_RUNTIME`): the runner names the booking on every item of a booked Mac towards a hub of `billing.api >= 4`.

## Hub

- `agent_hub.outbox.bodies.RuntimeBody.booking_id`; a `booking_id` on an item of another kind is refused `request_invalid`.
- `agent_hub.billing.device_state.API` is 4.
- `agent_hub.billing.mac.booking_of`: for a device that announced `mac.booking_runtime`, an item belongs only to the booking it names, and an item that names none belongs to no booking; for an older runner, an item is matched by workgroup and device as before.
- `agent_hub.billing.mac.uncovered_ms` covers an item by the minimum period only of that booking.
- `agent_hub.macbooking.outbox.mac_runtime` starts a member's booking only with an item that names it.
  It reads the booking without a lock first, and takes the audit lock and then the booking's row only for an item that starts one (the lock order of `agent_hub.macbooking.store`).

## Runner

- `agent_runner.mac.billing_vms` reads `runner.mac.booking_id` into `MeteredVm.booking_id`.
- `agent_runner.billing.meter` names `booking_id` on the item of such a Mac while `billing.state.bookings` holds (`billing.api >= 4`).

## Compatibility

- An older runner with this hub: it announces no `mac.booking_runtime` and names no booking, so the hub matches its items by workgroup and device as before; its bookings are neither charged twice nor left uncharged.
- This runner with an older hub: the hub's `billing.api` is 3, so the runner names no booking (an older hub refuses the field), and the hub matches as before.
- While the switch `mac_booking` is off no booking exists, and nothing changes in any order of release.
- The bound of the announcement: with this token and `mac.refusal` a fully configured central executor announces 57 tokens, one above the 56 of the hub before this change; this hub keeps up to 60 (contracts/changes/MAC-BOOKING-REFUSED.md, section Compatibility).
  A hub still on 56 keeps `mac.booking_runtime`, which sorts in the middle, but does not read it, and cuts only `wait.self_pull`; its `billing.api` is 3, so the runner names no booking towards it and that hub matches the items by workgroup and device as before.
