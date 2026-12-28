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
  Until PR-3672 a page left open over the update showed the error of an unreadable answer until it was loaded again, beside the bars it may already have had: it read the null figures as malformed, never as zero.
  Such a page is the likeliest cause, inferred and not proven, of the error `unavailable` the owner saw on 2026-12-28.
- Since PR-3672 ([ADR-2880](../../docs/platform/adr/2880-the-token-use-per-hour-is-read-from-day-rows.md) point 10) such a page gets its figures.
  It is recognised by `partial=true` without `order`, which the current web client and agent tool never send; it is never answered with null figures.
  Its request gets `429 rate_limited` with `Retry-After` until an answer is made, which that page shows as its error until its next read a minute later.
  Since PR-3797 the audit row of that `429` records the result `ok`: the hub accepted the read and ordered its figures, and the figures leave only through such durable rows.
  Its next read, with a new `until`, takes the newest made answer whose reads are on the disk (below) for the same user, route, organization, `since` and `minute` whose `until` lies at most 300 s from its own; that answer names its own `until` and is kept 300 s.
  Each read that takes an answer orders the figures of its own span for the next one, so from then on every read of the page draws bars.
  A request with `partial=true` and `order`, and every request without `partial`, is answered as before.
- An agent tool from before this change sends neither `partial` nor `order`, so its request cannot be told from the first one of the current clients: it keeps reporting `response_invalid` until it is updated.
- A made answer is handed out only once the audit rows of the reads that ordered it are on the disk ([ADR-063](../../docs/platform/adr/063-audit-completeness-and-volume.md) §3, amendment of 2026-12-28); until then the answer is the pending one with `state` `working`, which every client of this change already reads.
  The hub knows that from a confirmation of its own, outside every request, and compares no position in the log, so an answer whose read row a crash of the database lost is never handed out: the next request orders the figures anew.
  A failed order holds no figure, so its failure is answered at once, to one request, also of several at the same time; the next request orders the figures anew.
  The same holds for the summary and for an ordered span of `GET /v1/me/subscriptions/usage` (SUB-USAGE-ORDER).
  A page that names no order and takes a failure orders nothing with it, so its next read orders its span and draws bars with its repetition.
