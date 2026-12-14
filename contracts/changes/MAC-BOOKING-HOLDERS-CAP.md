# MAC-BOOKING-HOLDERS-CAP – contract changes (the holders of a Mac booking are capped)

Not additive for the agent tool: the booking of the four answers below gains a required key, and the agent tool checks the exact key set of a booking.
Reason: ADR-086 section 2 (no `GET` route answers without a bound); the booking of [ADR-1106](ADR-1106.md) listed every holder.

## API (`api/`)

- `workgroup-mac-booking.response.json`, `workgroup-mac-booking-post.response.json`,
  `workgroup-mac-booking-holder.response.json` and `workgroup-mac-booking-end.response.json`: `booking.holders` lists the
  newest 100 holders, oldest first (`maxItems` 100, `agent_hub.macbooking.store.HOLDERS_MAX`); the current holder is
  always among them.
- The booking gains the required boolean `holders_truncated`: true when older holders exist than the listed ones.

## Readers

- Agent tool and hub of the same release know the key (`agent_platform.mac.BOOKING_KEYS`); an older agent tool stops at
  every answer of `wg mac-booking` that carries a booking (`booking` not null; `response_invalid`: the read, `--book`,
  `--assign` and `--end`) until it is updated, from the first hub that serves this change on (DEV as soon as it is
  merged); an answer without a live booking (`booking` null) it still reads.
- The web client (`web/src/core/wg-settings/macBooking.ts`) reads the keys it knows and is unaffected.
