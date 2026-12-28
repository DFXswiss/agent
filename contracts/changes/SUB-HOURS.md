# SUB-HOURS – contract changes

ADR-027 section 3 (additive).
Request of 2026-12-07: "ich möchte hier auch ein Diagramm mit dem Tokenverbrauch pro
Stunde als Balken" – a bar chart of the token use per hour on "My subscriptions", next to the chart "net free"
(06-web.md section 4.0).
Amended by [ADR-3757](../../docs/platform/adr/3757-every-chart-fills-the-full-width.md) (2026-12-28): "next to" means one below the other, each chart in the full width, never side by side.
The hub sums the hours; the browser draws them and sums nothing.

## API (`api/INDEX.json`, section 4.8 of 03-api.md)
- Endpoint: `GET /v1/me/subscriptions/usage/hours` (`subscriptions-usage-hours`)
  - Right: `user`
  - Purpose: per hour of a span the tokens the usage overview counts: every use of the caller's own subscriptions and the caller's own use of other owners' subscriptions (ADR-103 section 3)

- New `api/subscriptions-usage-hours.request.json` (`since`, `until`, `minute`) and
  `api/subscriptions-usage-hours.response.json` (`since`, `until`, `minute`, `hours: [{start, tokens}]`).
- The span as `range` of the usage overview (`since` required, `until` default now, at most 92 days); `minute` (0 to
  55 in steps of 5, default 0) the minute after the full UTC hour at which the viewer's hours begin.
  Every hour from
  the one that holds `since` up to the one that holds the end is listed, oldest first, also an hour without use.
- Numbers only: no person, session or subscription.
  Only `hub.subscription_usage` holds tokens (five-minute slots,
  ADR-103 section 1); a token file of a platform device has none there and adds nothing.

## Fixtures (`fixtures/api/`)
- `subscriptions-usage-hours.request`: valid `day`, `half-hour-zone`; invalid `missing-since`, `minute-not-a-slot`,
  `extra-field`.
- `subscriptions-usage-hours.response`: valid `basic`, `half-hour-zone`; invalid `negative-tokens`, `missing-hours`,
  `extra-field`.

## Audit
Action `read.me.subscriptions.usage.hours` (group `read`), detail empty.

No event, outbox or device-state change.

Amended by SUB-WORKSPACE (ADR-896, 2026-12-10): the hours count everybody's use of the subscriptions the page lists,
split into `lines` per category and provider.
