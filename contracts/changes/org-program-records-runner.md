# An organization's records of the second program on the runner

ADR-027 section 3.
[ADR-1882](../../docs/platform/adr/1882-review-2-prefers-the-accepted-second-program-model.md), amendment of 2026-12-24: the runner keeps an organization's `openai_subscription` records by their ID.
Additive; no schema changes with this entry.

## The runner feature `model.program_records`

- `Agent-Features` of `GET /v1/device/ws` (ADR-060 decision 6, `agent_hub.device.features.PROGRAM_RECORDS`): the runner of this change announces `model.program_records`.
  It opens exactly the record an order names, renews each record by its ID and withdraws a deleted one from the sessions that hold exactly it.
- The hub orders a further record of an organization only to a device that announced it.
- An older runner does not announce it, so it never gets a further record ordered and never a login that names one; the organization's primary record keeps working there through `/v1/device/credentials/{org}/openai_subscription`.
- The runner version rises by one raise file of the kind `rule` (`runner_raises/PR-2634.json` of both packages, ADR-1299); the minimum runner version stays (ADR-1932).
- No change of the bound: a fully configured central executor announces 55 tokens, which fit the hub's 56 (`agent_hub.device.features.MAX_FEATURES`).

## The outbox item `quota` of a record of the second program

- `quota` with `subscription_id`, `unavailable: true` and, when the record needs a login, `need`: the renewing device sends it per record of an organization, never with a reading.
  The hub keeps the need for this kind as for the first program's; an item without `need` clears it.
- A hub before this change keeps no need of this kind and drops nothing else: the item is accepted as before.

## `subscriptions.api` 9

- The runner lists (`GET /v1/device/subscriptions?owner_id=&kind=openai_subscription`), renews (`PUT /v1/device/subscriptions/{id}`) and reports records of the second program by ID only towards a hub whose device state carries `subscriptions.api` 9 or higher.
- The hub announces 9 since this change, only while the feature `multi_agent` is on (else 6): its routes by record ID came with [org-program-subscriptions-manage.md](org-program-subscriptions-manage.md).
  Towards an older hub the runner renews the primary record as before.
- With this level the elected device also reports the need of an organization's primary record by its ID, whatever the switch `org_program_subscriptions` says; the hub stores it and tells the organization's admins once (`subscription.attention`).

## Change notices and deleted records

- The hub keeps one change notice per owner and kind; the list and the read of the primary record both clear it.
  The runner reads the list first and the primary record only once the list was read, so a failed list leaves the notice to the next reconcile.
  A record it could not read after the list (the hub unreachable, `5xx` or `429`) it reads again with the next reconcile, without a notice.
- Towards a hub with `subscriptions.api >= 9`, a runner that holds the organization's key and does not renew its records reads the list every 900 s, also without a notice, and the primary record only when the list names another ID or version of it than the runner caches, or when only one of the two has it.
  Both are existing calls: `GET /v1/device/subscriptions` and `GET /v1/device/credentials/{owner}/{kind}`.
- The hub answers a write without a request for a record it does not hold with `403` `forbidden`.
  It answers a device that lost the owner's key the same, and a read by ID with `404` in both cases, so neither proves a deletion.
  After `forbidden` or `not_found` the runner reads the owner's list (`GET /v1/device/subscriptions`) and drops its pending renewal only when a list it got does not name the record; a record the list names, or a list it did not get, keeps it.
  Since #2780 (raise file `runner_raises/PR-2780.json` of both packages) this covers the primary record of an organization or a person too; towards a hub below `subscriptions.api` 9, which has no list of this kind, its pending renewal stays.
- While the feature `multi_agent` is off, the hub answers the list of the kind `openai_subscription` empty, whatever it holds.
  So before an empty list of this kind purges a cached record or ends a pending renewal, the runner reads `GET /v1/device/state`, and without `subscriptions.api >= 9` there it takes the list for none.
- No route, field or answer of the hub changes.
  The runner version rises by the raise file `runner_raises/PR-2756.json` of both packages, which also covers the fields `files` and `files_from` of `test.run`; the minimum runner version stays.

## A rollback of the runner

- A pending renewal of a primary record (stored at the device, not yet confirmed by the hub) is kept where the release before keeps it, so an older runner writes it and nobody logs in again.
- A pending renewal of a further record waits in its own table until the newer runner is back.
