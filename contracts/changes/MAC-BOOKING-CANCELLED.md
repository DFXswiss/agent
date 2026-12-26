# MAC-BOOKING-CANCELLED – the device state names a booking a member cancelled

The decision is [ADR-1106](../../docs/platform/adr/1106-whole-mac-mini-booked-24-hours-per-workgroup.md), section 2: a member's booking that still waits for its box is cancelled at once, and nothing is charged.

ADR-027 section 3 (additive).
A member's booking is `pending` until the first runtime item of its Mac reaches the hub.
The runner may book the box before that item arrives; a member who cancels in between leaves the device a box of a booking the device state no longer named, which the runner kept until its own minimum period passed, and the items of that box named a `void` booking, which the hub charged as a Mac of no booking: up to 24 Mac hours for a booking that costs nothing.
From now on the hub names such a booking `cancelled`, the runner releases its box at once, and the hub charges its runtime nothing.

## Added

- Contract: `api/device-state.response.json`, section `mac_bookings`
  - Added: `cancelled`, optional, only `true`: an entry of a booking a member cancelled while it waited for its box, listed after the live bookings within its minimum period from the cancel, with `ends_at` the time of the cancel and no holder.
  - Absent on a live booking.
- Fixtures: `api/device-state.response` `valid/mac-bookings.json` (a cancelled entry) and `invalid/mac-booking-cancelled-false.json`.

## Hub

- `agent_hub.macbooking.store.cancelled_on_device`: the `void` bookings with `ended_by` of the device whose minimum period from the cancel has not passed, newest first, at most 100.
- `agent_hub.macbooking.device_state` lists them after the live bookings with `cancelled: true`.
- `agent_hub.billing.mac.cancelled`: a runtime item that names (`names_booking`, `booking_id`) a booking a member cancelled is charged nothing.

## Runner

- `agent_runner.mac.reconcile`: an entry with `cancelled` books no box and counts as no live booking; `agent_runner.mac.manager.Macs.cancel` ends the booking's Mac of the entry's workgroup at once with the reason `expired`, not at the end of its minimum period.

## Compatibility

- An older runner with this hub: it reads a cancelled entry as a booking without a holder that ends at the cancel, books no box for it and ends a box it has once its own minimum period passed, as before; the items of that box name the cancelled booking and are charged nothing.
- This runner with an older hub: no entry carries `cancelled`, and the runner ends a box of a booking the list no longer names once its minimum period passed, as before.
- An item without `names_booking` (an older runner, or metered before the runner read `billing.api` 4) is matched by workgroup and device as before.
- While the switch `mac_booking` is off the section is left out, and nothing changes in any order of release.
