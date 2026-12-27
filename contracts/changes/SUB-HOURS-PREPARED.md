# SUB-HOURS-PREPARED – contract changes

ADR-027 section 3 (additive), [ADR-2880](../../docs/platform/adr/2880-the-token-use-per-hour-is-read-from-day-rows.md).
Owner rule ADR-1191: every request within 100 ms; the token use per hour is read from the hub's stored sums, and a page that shows it reads a bounded amount whatever the hub has not summed yet.

## API

- `GET /v1/me/subscriptions/usage/hours` and `GET /v1/orgs/{org}/usage/hours` (`api/subscriptions-usage-hours.request.json`, `api/org-usage-hours.request.json`): the optional query parameter `partial` with the one value `true`.
  With it the caller takes an answer in which hours the hub still sums are missing.
  Without it every figure is complete, and the answer is the one of before, byte for byte.
  Any other value is `400 request_invalid` with the pointer `/partial`.
- `api/org-usage-hours.response.json` and `api/subscriptions-usage-hours.response.json`: `prepared`, only in the answer to `partial=true`.
  False: the hub still sums hours of the span, so tokens of older hours may be missing in every figure of the answer.
  That state ends by itself: the hub sums the rest in the background, and the next read of a client shows it.
  The sums of an answer hold in it as well: the lines add up to the hours, the hours to `total`.

## Clients and hubs of different versions

- An older client sends no `partial`: the hub answers it in full and sends no `prepared`, so it never shows a part as the whole.
  `agent-platform subscriptions hours` and `workspace-hours` send none either.
- The web client sends `partial=true` with every read and names an answer with `prepared` false above the bars.
- An older hub refuses the unknown parameter (`request_invalid`).
  The web client then reads once more without it, and the answer misses nothing.

## Fixtures (`fixtures/api/`)

- `org-usage-hours.request` and `subscriptions-usage-hours.request`: valid `partial`; invalid `partial-not-true`.
- `org-usage-hours.response` and `subscriptions-usage-hours.response`: valid `not-prepared` (false), `basic` (true); invalid `prepared-not-boolean`.
