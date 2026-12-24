# An organization's records of the second program on the runner

ADR-027 section 3.
[ADR-1882](../../docs/platform/adr/1882-review-2-prefers-the-accepted-second-program-model.md), amendment of 2026-12-24: the runner keeps an organization's `openai_subscription` records by their ID.
Additive; no schema changes with this entry.

## The runner feature `model.program_records`

- `Agent-Features` of `GET /v1/device/ws` (ADR-060 decision 6, `agent_hub.device.features.PROGRAM_RECORDS`): the runner of this change does not announce `model.program_records` yet, although it keeps, opens and withdraws the records by their ID.
  The feature promises the renewal of each record by its ID as well, which needs `subscriptions.api` 9 (below); the change that raises that level announces it.
- The hub orders a further record of an organization only to a device that announced it.
- So no runner gets a further record ordered yet, and none a login that names one; the organization's primary record keeps working there through `/v1/device/credentials/{org}/openai_subscription`.
- The runner version stays: it rises with the announcement (ADR-1299).

## The outbox item `quota` of a record of the second program

- `quota` with `subscription_id`, `unavailable: true` and, when the record needs a login, `need`: the renewing device sends it per record of an organization, never with a reading.
  The hub keeps the need for this kind as for the first program's; an item without `need` clears it.
- A hub before this change keeps no need of this kind and drops nothing else: the item is accepted as before.

## `subscriptions.api` 9

- The runner lists (`GET /v1/device/subscriptions?owner_id=&kind=openai_subscription`), renews (`PUT /v1/device/subscriptions/{id}`) and reports records of the second program by ID only towards a hub whose device state carries `subscriptions.api` 9 or higher.
- The hub announces 9 with its routes by record ID; until then the runner renews the primary record as before.
