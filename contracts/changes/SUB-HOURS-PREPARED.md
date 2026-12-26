# SUB-HOURS-PREPARED – contract changes

ADR-027 section 3 (additive), [ADR-2880](../../docs/platform/adr/2880-the-token-use-per-hour-is-read-from-day-rows.md).
Owner rule ADR-1191: every request within 100 ms; the token use per hour is read from the hub's stored sums, and a request reads only a few hours that are not summed yet.

## API

- `api/org-usage-hours.response.json` and `api/subscriptions-usage-hours.response.json`: optional `prepared`, false while the hub still sums hours of the span, so that tokens of older hours may be missing in every figure of the answer.
  That state ends by itself: the hub sums the rest in the background, and the next read of a client shows it.
  The sums of an answer hold in it as well: the lines add up to the hours, the hours to `total`.
- An older hub sends no `prepared`, and its figures miss nothing.
  An older client ignores the field.
- A client never shows an answer with `prepared` false as complete: the web names it above the bars, `agent-platform subscriptions hours` and `workspace-hours` add `note`.

## Fixtures (`fixtures/api/`)

- `org-usage-hours.response` and `subscriptions-usage-hours.response`: valid `not-prepared` (false), `basic` (true); invalid `prepared-not-boolean`.
