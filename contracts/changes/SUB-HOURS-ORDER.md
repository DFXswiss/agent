# SUB-HOURS-ORDER – the token use per hour is ordered and its answer fetched

The decision is [ADR-2880](../../docs/platform/adr/2880-the-token-use-per-hour-is-read-from-day-rows.md), point 9, by [ADR-1191](../../docs/platform/adr/1191-every-hub-api-call-answers-within-100-ms.md), section 4 ("accept and return").
The hub read, computed and encoded the bars of both charts "Token use per hour" inside the request, so six or more requests at once waited for each other's processor time and went over 100 ms.
The way is the one of the summary ([SUB-SUMMARY-ORDER](SUB-SUMMARY-ORDER.md)): the same helper, the same thread, the same limits.

## API

For `GET /v1/me/subscriptions/usage/hours` and `GET /v1/orgs/{org}/usage/hours`:

- `api/subscriptions-usage-hours.request.json` and `api/org-usage-hours.request.json`: the optional query parameter `order`, the `order.id` of the answer before.
  A malformed one is `400 request_invalid` with the pointer `/order`.
- `api/subscriptions-usage-hours.response.json` and `api/org-usage-hours.response.json`: two distinct shapes.
  `pending` has `order` `{id, state}` and no figures yet: every field of figures is null, `prepared` is absent, and `state` is `waiting` or `working`.
  `complete` has every figure and no `order`; `prepared` may be absent, so the answers of an older hub are valid.
  `since`, `until` and `minute` of a pending answer are the checked span: for a request that names a kept order the one that order was left with, for every other request its own, also when it shares an order that waits.
  For a span without `until`, `until` is the time of that check; the figures end when the work begins (below).
- A request without `order` leaves an order and answers at once.
  The client asks again with `order` and its other parameters unchanged until the answer holds the figures.
- A request with an order the hub does not keep leaves a new one, and its answer names it: the client goes on with that one.
- Every answer with figures names `prepared` ([SUB-HOURS-PREPARED](SUB-HOURS-PREPARED.md)).
  `partial=true` changes nothing; any other value is `400 request_invalid` with the pointer `/partial`.

## Hub

- An order belongs to the user who left it, to its route, to its organization and to its `since`, `until` and `minute`: named with anything else it is unknown.
- The span is checked when a request leaves an order and not again when it is fetched.
  The new order of a request whose answer may no longer be handed out (below) keeps the span checked for the order it replaces: the longest span would be too long by then, and its client asked for nothing new.
- The membership in the organization is checked in every request, also in one that only fetches the answer.
- A made answer of the caller's own route is handed out only while the caller may still see every subscription it shows.
  When a membership, a release, the pool or a record is lost, the request leaves a new order for the same span.
- The work begins after the request, so no figure is older than its request; a span without `until` ends when the work begins, at the latest after the 2,210 hours an answer may hold.

## Clients

- The web and the agent tool ask again after 0.1 s, then with longer pauses of at most 0.5 s.
  They send no request later than a minute after their first one, however long the answers take, and then stop: the web shows the error it shows for an unreadable answer, the tool ends with `hub_refused` (`hours_waiting`).

## Fixtures

- `org-usage-hours.request` and `subscriptions-usage-hours.request`: valid `order`; invalid `order-malformed`.
- `org-usage-hours.response` and `subscriptions-usage-hours.response`: valid `order`; invalid `order-state-unknown`, `order-with-one-figure`, `order-with-prepared`, `figures-with-order`, `one-figure-null` and `null-figures-without-order`.

## Compatibility

- These clients with an older hub: it sends no `order`, so the first answer holds the figures, and without `prepared` they miss nothing.
- An older agent tool with this hub reports `response_invalid` for `subscriptions hours` and `subscriptions workspace-hours` until it is updated.
- The hub delivers the web client itself (`src/agent_hub/static`), so both change together.
  A page left open over the update shows the error of an unreadable answer until it is loaded again, beside the bars it may already have: it reads the null figures as malformed, never as zero.
