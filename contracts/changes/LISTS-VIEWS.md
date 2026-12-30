# LISTS-VIEWS – the hub orders, searches and filters four list pages

The owner's rule: only a page whose single purpose is a list has no limit of entries, and it has a search, filters and an order (`docs/platform/spec/06-web.md` section 12.3c).
A browser may do that only over a list it has read to its end, so the hub does it by stored values (KONZEPT E-101).

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameters gets exactly the answer of before.

## Changed

- `api/workgroup-logs.request.json` (`GET /v1/workgroups/{wg}/logs`): optional `sort`, `q` (in the LogQL text) and `outcome` (`running`, `ok`, `params_invalid`, `upstream_error`, `timeout`).
- `api/me-step-confirmations.request.json` (`GET /v1/me/step-confirmations`): optional `sort` and `q` (in the method, the route and the target).
- `api/platform-invites-list.request.json` (`GET /v1/platform/invites`): optional `sort` and `q` (in the ID).
- `api/me-audit.request.json` (`GET /v1/me/audit`): optional `sort`, not together with `credential`.
- No response changes.

## Meaning

- `sort` is `newest`, the order of the list without it, or `oldest`, the same order the other way round.
- `q` is a text of 1 to 128 characters that is not blank and holds no control character; a row fits when one of the named columns holds it, whatever its case.
- Each of them asks for a page: `next_before` is there, and `limit` is 50 without one.
- A cursor belongs to its order, search and filter; with any other it is `400 request_invalid` at `/before`.
- A malformed value is `400 request_invalid` at the name of the parameter.
- With `q` or `outcome` a page reads at most 250 rows behind its cursor, for no index knows a part of a text.
  So a page may hold fewer rows than `limit`, even none, and `next_before` null alone is the end, as for the audit of a target.
- With `q` or `outcome` the `total` is counted in the statement of the page, as for every search of the hub, and named only when it is right: on the first page, when the whole list has fewer than 250 rows.
  Every other page of a search names none, and a client concludes nothing from that.

## Who sees which field

No parameter reaches a value the answer does not show this reader: the condition of the readable rows stands in front of the search, the filter and the order.

- Log queries: every reader of the workgroup sees `started_at`, `outcome` and the LogQL text of every row.
- Confirmations: the person, and the agents of the person, see the own open ones with method, route, target and times.
- Platform invitations: with the role `inviter` all of them; without it, while `open_platform_invites` is on, only the ones this user created, also in the search and its total.
- Account audit: the rows of the person's own account; the order is their `seq`.

## Not offered

- The organization's audit has no order `oldest`: the walk that keeps it bounded for every filter and reader goes downwards only (`agent_hub.audit.walk`).
  Its filters and its time window stay as they are.
- The state of an invitation is no order and no filter: it follows from three stored times and the clock.
- The account audit has no search by action: no index holds the actions of an account, and its rows are found from index entries alone.

## Search text and logs

- The text travels in the query of a signed `GET`.
  uvicorn's own line of a request named the whole query, also the search texts of the fleet and the device lists; the hub now cuts it off (`agent_hub.cli.WithoutQuery`).
- The read log keeps only a fingerprint of the query, as before.

## Compatibility

- An older client works with a newer hub: it sends none of them.
- An older hub refuses them with `400 request_invalid`; the web client then reads the list as before and shows neither an order nor a search.

## Hub

- `agent_hub.events.views` is the one mechanism of the three lists of one table; `agent_hub.audit.query.account_statement` reads its four indexes backwards for `oldest`.
- No new index: `log_query_wg`, `step_confirmation_open`, `invite_platform` and `invite_platform_by` are read forwards or backwards.
- Tests: `tests/platform/hub/events/test_views.py`, `tests/platform/hub/audit_api/test_list.py`, the timing in `tests/platform/hub/events/test_totals_timing.py`.

## Fixtures

- `workgroup-logs.request`: `valid/view.json`, `invalid/outcome-unknown.json`, `invalid/search-blank.json`.
- `me-step-confirmations.request`: `valid/view.json`, `invalid/sort-unknown.json`.
- `platform-invites-list.request`: `valid/view.json`, `invalid/sort-state.json`.
- `me-audit.request`: `valid/oldest.json`, `invalid/sort-action.json`.
