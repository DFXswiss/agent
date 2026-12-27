# SUB-HOURS-PREPARED – contract changes

ADR-027 section 3 (additive), [ADR-2880](../../docs/platform/adr/2880-the-token-use-per-hour-is-read-from-day-rows.md).
Owner rule ADR-1191: every request within 100 ms; the token use per hour is read from the hub's stored sums, and each statement of the hub reads a bounded amount whatever it has not summed yet.

## API

- `api/org-usage-hours.response.json` and `api/subscriptions-usage-hours.response.json`: `prepared`, in every answer with figures.
  False: the hub still sums past hours of the span, so tokens of older hours may be missing in every figure of the answer.
  Late use that waits to be summed and the newest hours of a job that is late are in every answer and never make it false.
  That state ends by itself: the hub sums the rest in the background, and the next read of a client shows it.
  The sums of an answer hold in it as well: the lines add up to the hours, the hours to `total`.
- `GET /v1/me/subscriptions/usage/hours` and `GET /v1/orgs/{org}/usage/hours` (`api/subscriptions-usage-hours.request.json`, `api/org-usage-hours.request.json`): the optional query parameter `partial` with the one value `true`; any other value is `400 request_invalid` with the pointer `/partial`.
  It asked for an answer that names `prepared` while the hub still had an unbounded read for the other clients.
  Since [SUB-HOURS-ORDER](SUB-HOURS-ORDER.md) no client reads figures without `prepared`, so `partial=true` changes nothing.

## Clients and hubs of different versions

- The web client names an answer with `prepared` false above the bars; `agent-platform subscriptions hours` and `workspace-hours` give it with a `note`.
- An older hub sends no `prepared` to a client that names no `partial`, and its figures miss nothing.

## Fixtures (`fixtures/api/`)

- `org-usage-hours.request` and `subscriptions-usage-hours.request`: valid `partial`; invalid `partial-not-true`.
- `org-usage-hours.response` and `subscriptions-usage-hours.response`: valid `not-prepared` (false), `basic` (true); invalid `prepared-not-boolean`.
