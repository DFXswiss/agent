# MAC-BOOKING-HOLDERS-CAP – contract changes (the holders of a Mac booking are capped)

Not additive for the agent tool and the web client: the booking of the four answers below gains a required key, the agent tool checks the exact key set of a booking and the web client requires the key.
Reason: ADR-086 section 2 (no `GET` route answers without a bound); the booking of [ADR-1106](ADR-1106.md) listed every holder.

## API (`api/`)

- `workgroup-mac-booking.response.json`, `workgroup-mac-booking-post.response.json`,
  `workgroup-mac-booking-holder.response.json` and `workgroup-mac-booking-end.response.json`: `booking.holders` lists the
  newest 100 holders, oldest first (`maxItems` 100, `agent_hub.macbooking.store.HOLDERS_MAX`); the current holder is
  always among them.
- The booking gains the required boolean `holders_truncated`: true when older holders exist than the listed ones.

## Readers

- Agent tool and hub of the same release know the key (`agent_platform.mac.BOOKING_KEYS`); the agent tool checks the
  exact key set of a booking, so tool and hub must be of the same release in each environment.
- Both directions break the same way, only for an answer of `wg mac-booking` that carries a booking (`booking` not
  null) and only where the switch `mac_booking` (`src/agent_hub/features.json`) is on; an answer without a live booking
  (`booking` null) every agent tool still reads.
  - An older agent tool against a hub with this change reports `response_invalid`, because the booking carries the
    unknown key `holders_truncated`.
  - An agent tool of this version against an older hub reports `response_invalid`, because the booking lacks the
    required key `holders_truncated`.
- The agent tool checks the answer after the hub carried out the write, in both directions: its `--book` makes the
  booking and its `--end` ends it at the hub although the tool reports `response_invalid`, and a repeated `--book`
  then gets `409 conflict` (`exists`).
  Only the read and `--assign` change nothing (`--assign` stops at the read before its write).
- The window is real: the guide installs the agent tool from `main`, while each hub follows its own branch.
  After the merge into `develop` the published agent tool is the older one against the DEV hub and then the STG hub;
  once the change is on `main`, the updated agent tool meets the production hub without the change until production
  is released.
  Use `--book`, `--end` or `--assign` only with an agent tool of the hub's release.
- The web client (`web/src/core/wg-settings/macBooking.ts`, `parseBooking`) reads the flag and refuses a booking without
  it (`response_invalid`); the hub serves the web client of its own release (ADR-019), so both change together.
