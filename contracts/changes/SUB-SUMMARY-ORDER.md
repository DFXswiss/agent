# SUB-SUMMARY-ORDER – the figures of "My subscriptions" are ordered and their answer fetched

The decision is [ADR-2721](../../docs/platform/adr/2721-read-the-course-from-prepared-rows-only.md), point 10, by [ADR-1191](../../docs/platform/adr/1191-every-hub-api-call-answers-within-100-ms.md), section 4 ("accept and return").
The hub read, computed and encoded the figures inside `GET /v1/me/subscriptions/summary`, so several requests at once waited for each other's processor time and went over 100 ms.

## API

- `api/subscriptions-summary.request.json`: the optional query parameter `order`, the `order.id` of the answer before.
  A malformed one is `400 request_invalid` with the pointer `/order`.
- `api/subscriptions-summary.response.json`: the optional `order` `{id, state}`.
  An answer with it holds no figures yet: `general` and `fable` are null, and `state` is `waiting` or `working`.
- A request without `order` leaves an order and answers at once.
  The client asks again with `order` and its other parameters unchanged until the answer holds the figures.
- A request with an order the hub does not keep leaves a new one, and its answer names it: the client goes on with that one.
- `cursor` is accepted and ignored: every answer holds the whole course, `history_page.next` is null and `counted` is `total`.

## Hub

- `agent_hub.subscriptions.orders` makes the answers one after the other in one thread, outside every request.
- The work of an order begins after the request that left it, so no figure is older than its request.
  Requests of one user for the same figures share an order that has not begun.
- An answer lies in the memory of the hub's one process for 60 seconds, at most 64 of them.
  Only the user who left the order fetches it.

## Clients

- The web and the agent tool ask again after 0.1 s, then with longer pauses of at most 0.5 s.
  They stop after a minute: the web shows the error it shows for an unreadable answer, the tool ends with `hub_refused` (`summary_waiting`).

## Fixtures

- `api/subscriptions-summary.request/valid/order.json` and `invalid/order-malformed.json`.
- `api/subscriptions-summary.response/valid/order.json` and `invalid/order-state-unknown.json`.

## Compatibility

- These clients with an older hub: it sends no `order`, so the first answer holds the figures.
- An older agent tool with this hub reports `response_invalid` for `subscriptions list`, `subscriptions summary` and `subscriptions history` until it is updated.
  A way for it that answers with the figures at once would keep their work inside the request.
- The hub delivers the web client itself (`src/agent_hub/static`), so both change together; a page left open over the update shows no figures until it is loaded again.
