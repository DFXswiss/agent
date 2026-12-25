# MAC-BOOKING-REFUSED – the hub names which refusal of a mac.request it is

The decision is [ADR-1106](../../docs/platform/adr/1106-whole-mac-mini-booked-24-hours-per-workgroup.md), section 3.

ADR-027 section 2 (additive, behind a device feature).
While the hub decides bookings, step 5c of the registration refuses a `mac.request` with `workvm_unavailable` for two reasons: the workgroup's booking still waits for the `mac.request` that created it, or the booked Mac is in the stock of another device than the session's.
The closed list of error codes stays as it is, so both refusals share the code.
The session acts differently on each: it asks again shortly while the booking is pending, and it tells the person when the Mac stays on another device.

## Added

- Contract: `api/device-operations.response.json`, the branch of a refusal
  - Added: `mac_booking_refused`, `pending` or `elsewhere`, only for a `mac.request` that step 5c refused.
  - Only to a device whose runner announced the feature `mac.refusal`: the parser of an older runner refuses every field it does not know.
  - Not on a repetition of the registration, which answers the code alone.
- Device feature: `mac.refusal` (`agent_runner.sync.ws.FEATURES`, `agent_hub.device.features.MAC_REFUSAL`): the runner reads `mac_booking_refused` of a registration answer.

## Hub

- `agent_hub.macbooking.registration.refusal` answers the reason, and `CODES` maps it to the code `workvm_unavailable`.
- `registration.refused_field` names the reason in the answer when the decision written is still that refusal.
- No new statement: the reason is the one lookup of the booking step 5c did before.

## Runner

- `register.Decision.mac_refused` from the answer; the field only with a rejection `workvm_unavailable`.
- `pipeline._refusal` names `failures.MAC_REFUSALS` of the reason: ask again shortly for `pending`, tell the person when it persists for `elsewhere`.
- Without the field the refusal keeps the neutral reason of its code (`failures.hub_reason`).

## Fixtures

- `api/device-operations.response/valid/mac-booking-refused.json` and `invalid/mac-booking-refused-unknown.json`.

## Compatibility

- An older runner with this hub: it announces no `mac.refusal`, so the hub names no reason and the runner keeps the neutral reason.
- This runner with an older hub: the hub names no reason, so the runner keeps the neutral reason.
- While the switch `mac_booking` is off nothing changes in any order of release.
- The bound of the announcement: with `mac.refusal` and `mac.booking_runtime` a fully configured central executor announces 57 tokens, one above the 56 of the hub before this change.
  This hub keeps up to 60 (`agent_hub.device.features.MAX_FEATURES`), and `devices[].features` of `api/me-devices.response.json` takes 60 (`maxItems`, before 56).
  A hub still on 56 keeps both new tokens, which sort in the middle and which it does not read, and cuts only the last sorted token, `wait.self_pull`: it then sends that executor the `events` hints it does not consume, which the runner ignores.
  Every announcement of 56 tokens or fewer stays whole there.
