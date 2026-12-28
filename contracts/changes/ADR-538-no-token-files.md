# ADR-538 – A token file of a platform device is no subscription

Contract change (ADR-027 section 3) of the amendment of 2026-12-27 to
[ADR-538](../../docs/platform/adr/538-a-runner-is-only-hardware.md): an entry that counts as a subscription always has a mail address, and a token file can have none.
No field, value or item kind is removed: older web clients, agent tools, runners and hubs keep working.

## The hub sends less

- `GET /v1/me/subscriptions/summary`: no row with the source `operator`, no `entry`, and `by_file` is always false; `owner_requests` names records only.
- `GET /v1/orgs/{org}/quotas`: `operator.subscriptions` is always empty, also as a page (`limit`, `part=subscriptions`; the totals are 0); `operator.granted` keeps its meaning, because the grant `org_operator_subscriptions` releases the further subscriptions with the use `pool`.
- `GET /v1/me/attention/summary`: `subscription_requests` counts records only.
- `GET /v1/health/subscriptions`, `GET /v1/sessions/{id}/subscriptions` and the orders of a session name no token file; answers about orders and decisions before 2026-12-27 still do.
- `GET /v1/me`: `platform` of the decisions that wait for a reading counts no new decision.

## The hub reads less

- The query `names` of `GET /v1/me/subscriptions/summary` is accepted and ignored, whatever it holds: it matched token files to records by their name.
- The outbox item `operator_quota` of an older runner is accepted and nothing of it is stored, so the outbox of that runner goes on.
- An org device that sends it still gets `403 forbidden`.

## The runner

- It sends no `operator_quota` any more.
- An order with the source `file`, which only an older hub gives, is refused with `access_refused` and the reason `missing`; the hub then decides again.

## Fixtures

- `api/subscriptions-summary.response/{valid/fixed-readings,valid/shared,valid/limit,valid/page-owner-requests,valid/page-parts,invalid/*}.json` hold no token file.
- `outbox/item/valid/operator_quota.json` and `outbox/operator_quota/` stay: the item is still accepted.
