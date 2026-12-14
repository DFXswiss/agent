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

- Agent tool and hub of the same release know the key (`agent_platform.mac.BOOKING_KEYS`).
  The agent tool checks the exact key set of a booking (`agent_platform.mac._checked_booking`), so the version skew
  breaks in both directions.
  It breaks only for an answer of `wg mac-booking` that carries a booking (`booking` not null), and only where the
  switch `mac_booking` (`src/agent_hub/features.json`) is on.
  An answer without a live booking (`booking` null) every agent tool still reads.
  - An older agent tool against a hub with this change reports `response_invalid`: the booking carries the key
    `holders_truncated` that the older tool does not know.
  - An agent tool with this change against an older hub reports `response_invalid` as well: an older hub sends no
    `holders_truncated`, which this tool requires.
- The agent tool checks the answer after the hub carried out the write, in both directions: its `--book` makes the
  booking and its `--end` ends it at the hub although the tool reports `response_invalid`, and a repeated `--book`
  then gets `409 conflict` (`exists`).
  Only the read and `--assign` change nothing (`--assign` stops at the read before its write).
- The guide installs the agent tool from `main`, while each hub follows its own branch, so the skew happens in both
  directions during a rollout: after the merge into `develop` the published agent tool is the older one against the
  hubs that already carry this change, and once the change is on `main` the published agent tool is the newer one
  against the hubs that do not carry it yet.
  An agent tool installed before the change reached `main` stays the older one until it is installed again from `main`
  (`src/agent_platform/guide.md`, section `0. Install the tool`: to update, run its third line, `uv pip install`,
  again).
  While only one of the agent tool in use and the hub it talks to carries this change, a `--book` or `--end` of
  `wg mac-booking` that the hub carries out takes effect there and still reports `response_invalid`, a refused one
  reports the hub's refusal as before, and `--assign` stops at its read.
  The read of an answer without a live booking works throughout.
- The web client (`web/src/core/wg-settings/macBooking.ts`, `parseBooking`) reads the flag and refuses a booking without
  it (`response_invalid`); the hub serves the web client of its own release (ADR-019), so both change together.
