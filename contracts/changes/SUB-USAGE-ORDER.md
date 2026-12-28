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
- A request without `order` for a running window (`five_hour`, `week`) is answered with the figures at once, as before.
- A request without `order` for a `range` is answered at once with `429 rate_limited` and `Retry-After: 1` while the hub makes its figures.
  The same request again fetches them; they are given once.

## Hub

- `agent_hub.subscriptions.orders` makes the answers in the one thread that also makes the figures of "My subscriptions" (SUB-SUMMARY-ORDER).
- An order belongs to its user and to this call: no other user and no other call fetches it.
- A span without `until` ends when the work of the order begins, at most 92 days after `since`.
- The span is checked when its order is left and not again when it is asked for, so one of almost 92 days stays valid while its client asks again.
- An order answers the parameters it was left for: a request that names it with others leaves an order of its own.
- Since the follow-up of PR-3672 ([ADR-063](../../docs/platform/adr/063-audit-completeness-and-volume.md) §3, amendment of 2026-12-28) a made answer leaves only once the audit rows of the reads that ordered it are on the disk.
  Until then a request with `order` gets the pending answer with `state` `working`, and a request without `order` for a `range` gets the `429` again; its answer stays kept until it may leave.
  The answers that hold no figure (the pending answer, that `429`, the failure of the work) commit their audit rows without waiting for the disk; an answer with the figures of a running window commits as before.
  Since PR-3797 the audit row of that `429` records the result `ok`, since the hub accepted the read and ordered its figures; the hub's own request limit and every refusal keep their result.
  A failure of the work is the answer of one request; the next one leaves a new order.
  No field and no status changes, so every client of this change reads these answers already.

## Clients

- The web and the agent tool order the period `range`, whose span has no bound but 92 days; `five_hour` and `week` they ask as before.

## Fixtures

- `api/subscriptions-usage.request/valid/order-new.json`, `valid/order.json` and `invalid/order-malformed.json`.
- `api/subscriptions-usage.response/valid/order.json` and `invalid/order-state-unknown.json`.

## Compatibility

- An older client with this hub sends no `order`.
  The agent tool has waited a `429` out and repeated the request by itself since 2026-12-09 (#783), so its user gets the figures about a second later and no command fails.
  A page opened before the change, and an agent tool from before 2026-12-09, show the refusal for a chosen span; asked again within a minute, they get the figures.
- These clients with an older hub: it refuses the parameter it does not know, and the client asks again without it.
- So neither side has to be updated first.
