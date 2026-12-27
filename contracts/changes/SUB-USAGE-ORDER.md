# SUB-USAGE-ORDER – the use of a long span is ordered and its answer fetched

The decision is [ADR-103](../../docs/platform/adr/103-subscription-usage-per-person.md), section 9, by [ADR-1191](../../docs/platform/adr/1191-every-hub-api-call-answers-within-100-ms.md), section 4 ("accept and return").
The hub read and computed the use of a chosen span inside `GET /v1/me/subscriptions/usage`; over many subscriptions or many days that took longer than 100 ms.

## API

- `api/subscriptions-usage.request.json`: the optional query parameter `order`, `new` or the `order.id` of the answer before.
  A malformed one is `400 request_invalid` with the pointer `/order`.
- `api/subscriptions-usage.response.json`: the optional `order` `{id, state}`.
  An answer with it holds no figures yet: `subscriptions`, `people` and `people_total` are null, and `state` is `waiting` or `working`.
- `order=new` leaves an order and is answered at once.
  The client asks again with the `id` and its other parameters unchanged until the answer holds the figures.
- A request with an order the hub does not keep leaves a new one, and its answer names it: the client goes on with that one.
- A request without `order` is answered with the figures at once, as before.

## Hub

- `agent_hub.subscriptions.orders` makes the answers in the one thread that also makes the figures of "My subscriptions" (SUB-SUMMARY-ORDER).
- An order belongs to its user and to this call: no other user and no other call fetches it.
- A span without `until` ends when the work of the order begins.

## Clients

- The web and the agent tool order the period `range`, whose span has no bound but 92 days; `five_hour` and `week` they ask as before.

## Fixtures

- `api/subscriptions-usage.request/valid/order-new.json`, `valid/order.json` and `invalid/order-malformed.json`.
- `api/subscriptions-usage.response/valid/order.json` and `invalid/order-state-unknown.json`.

## Compatibility

- An older client with this hub sends no `order` and gets the figures in the first answer.
  Its long span is still made inside the request and can take longer than 100 ms, until the client is updated.
- These clients with an older hub: it refuses the parameter it does not know, and the client asks again without it.
- So neither side has to be updated first.
