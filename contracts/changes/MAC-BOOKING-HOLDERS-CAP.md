# MAC-BOOKING-HOLDERS-CAP – contract changes (the holders of a Mac booking are capped)

ADR-027 section 3 (additive for the hub's answers: the hub sends the new field; a client that knows it reads it).
Reason: ADR-086 section 2 (no `GET` route answers without a bound); the booking of [ADR-1106](ADR-1106.md) listed every holder.

## API (`api/`)

- `workgroup-mac-booking.response.json`, `workgroup-mac-booking-post.response.json`,
  `workgroup-mac-booking-holder.response.json` and `workgroup-mac-booking-end.response.json`: `booking.holders` lists the
  newest 100 holders, oldest first (`maxItems` 100, `agent_hub.macbooking.store.HOLDERS_MAX`); the current holder is
  always among them.
- The booking gains the required boolean `holders_truncated`: true when older holders exist than the listed ones.
- Readers: the agent tool (`agent_platform.mac.BOOKING_KEYS`) takes the new key; the web client
  (`web/src/core/wg-settings/macBooking.ts`) reads the keys it knows and ignores the new one.
