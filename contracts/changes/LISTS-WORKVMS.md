# LISTS-WORKVMS – the work VMs of a session, page by page

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new value gets exactly the answer of before.

## Changed
- `api/monitoring-overview.request.json`: `part=session` with `session`: one page of the work VMs of that session with `before` and `limit` (1 to 200, 50 without it).
- `api/monitoring-overview.response.json`: with it `sessions` holds that session, `workvms` the page, `total` and `workvms_total` the number of all its work VMs, `next_before` the cursor; `devices` and `vms` are empty.

## Hub
- `part=vm` gives at most `limit` work VMs of each session, so those after the first 200 were on no page.
- The page is ordered by the ID of the work VM: the time of the newest sample changes with every sample, so a cursor on it would skip some.
- A session the member does not see is `404 not_found`; a work VM whose deletion the runner confirmed is on no page, as in the overview.

## Compatibility
- An older client works with a newer hub: it never sends the value.
- An older hub refuses it with `400 request_invalid`; the web client ships with its hub.

## Fixtures
- `monitoring-overview.request`: `valid/workvms-of-a-session.json`, `invalid/session-no-id.json`; `monitoring-overview.response`: `valid/workvms-of-a-session.json`.
