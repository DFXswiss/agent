# LISTS-ADMIN – the lists of the administration, the subscriptions and the account, page by page and with their number

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameters gets the answer of before; only the monitoring overview and the audit rows of one task name a number more by themselves.

## New
- `GET /v1/me/passkeys?before=&limit=`: the active passkeys of the account, newest first, with `next_before` and `total`.
- Audit `read.me.passkeys`.

## Changed
- `api/me.request.json`: optional `passkeys` (1 to 200), the newest passkeys only; `api/me.response.json`: with it `passkeys_total`.
- `api/me-step-confirmations.request.json`, `api/me-devices.request.json`, `api/me-quotas.request.json`: optional `before` and `limit`; their responses: with one of them `next_before` and `total`.
- `api/org-access.response.json`: `total`, the members, on a page (`after`, `limit` or `members`).
- `api/org-support.request.json`: optional `limit`, `part` (`releases`, `people`) and `before`; the response: `releases_total` and `people_total`, or the page of the part.
- `api/org-quotas.request.json`: optional `limit`, `part` (`subscriptions`) and `before`; the response: `own.windows_total` and `operator.subscriptions_total`, or the page of the part.
- `api/org-subscriptions.request.json`: optional `limit`, `part` (`subscriptions`, `program_records`) and `before`; the response: `subscriptions_total` and `program_records_total`, or the page of the part.
- `api/subscriptions-list.request.json`: optional `limit`, `part` (`subscriptions`, `shared`) and `before`; the response: `subscriptions_total` and `shared_total`, or the page of the part.
- `api/subscriptions-usage.request.json`: optional `limit`, `part` (`subscriptions`, `people`) and `before`; the response: `subscriptions_total`, `people_count` of a subscription, `by_session_count` of a person in it and `subscriptions_count` of a person, or the page of the part.
- `api/subscriptions-summary.request.json`: optional `limit`, `sort` (`least_free`, `usable_again`) and, with `variant`, `before`; the response: `subscriptions_total` and `next_before` of a variant and `orgs_total` of the urgency holds.
- `api/subscription-limits.request.json`: optional `limit`; the response: with it `total`.
- `api/platform-fleet.request.json`: optional `limit`, `part` (`devices`, `vms`), `before` and `device`; the response: `devices_total`, `vms_total` and `vms_total` of a device, or the page of the part.
- `api/monitoring-overview.response.json`: `vms_total` and `sessions_total` of a device and `sessions_total` of a VM.
- `api/org-audit.response.json`: `total` on a page of the rows of one task.

## What a client must know
- `limit` alone gives at most that many rows of each list with its number; `part` gives one page of one list as `next_before`, `total` and the list, and `before` is the `next_before` of the page before.
- `total` of the members, of the confirmations, of the support releases and people and of the limits is counted up to 10001, which means that many or more; `total` of the audit rows of a task up to 1001.
- Every other number of this change is exact.
- `total` of the audit rows is absent when the newest rows do not settle it within the bound: a client then shows no number, never a zero.
- A page and its number come from one snapshot of the database.
- A name is sealed, so the hub pages by time or ID and never by name.
- `least_free` and `usable_again` read the limits of now: a subscription can change its place between two pages.
- The lists inside a row of the usage end at `limit`, and their numbers say how many there are; they have no pages of their own.

## Compatibility
- An older client works with a newer hub: it sends none of the parameters and ignores the new fields.
- An older hub answers the new route with `404` and the new parameters with `400 request_invalid`; the web client ships with its hub.

## Fixtures
- Request and response of `me-passkeys` and the audit detail `read.me.passkeys`.
- Each changed request and response: valid examples with the new parameters and fields, and their invalid counterparts.
