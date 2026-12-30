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
- No response gets a new field; the descriptions of `total` name the answers that hold it.

## Meaning

- `sort` is `newest`, the order of the list without it, or `oldest`, the same order the other way round.
- `q` is a text of 1 to 128 characters that is not of spaces alone and holds no control character (U+0000 to U+001F, U+007F to U+009F); the pattern of the contracts and the hub take the same texts.
  A row fits when one of the named columns holds it, whatever its case.
- Each of them asks for a page: `next_before` is there, and `limit` is 50 without one.
- A cursor belongs to its order, search and filter; with any other it is `400 request_invalid` at `/before`.
  With `sort`, a cursor of the account audit belongs to its time window (`from`, `to`) as well; a request without `sort` keeps the cursor of before.
- A malformed value is `400 request_invalid` at the name of the parameter.
- With `q` or `outcome` a page reads at most 250 rows behind its cursor, for no index knows a part of a text.
  So a page may hold fewer rows than `limit`, even none, and `next_before` null alone is the end, as for the audit of a target.
- With `q` or `outcome` no answer names a `total` and the hub counts nothing: no stored number holds the hits of a search (KONZEPT E-101).
  A page with `sort` alone names the `total` of the list as before.

## Who sees which field

No parameter reaches a value the answer does not show this reader: the condition of the readable rows stands in front of the search, the filter and the order.

- Log queries: every reader of the workgroup sees `started_at`, `outcome` and the LogQL text of every row.
- Confirmations: the person, and the agents of the person, see the own open ones with method, route, target and times.
- Platform invitations: with the role `inviter` all of them; without it, while `open_platform_invites` is on, only the ones this user created, also in the search.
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
- The log of an older hub holds the whole query, so the web client sends a search text only after an answer of this list has shown that the hub knows the parameters.
  A page opened with a saved search first asks with `sort` alone and searches after that answer.

## Hub

- `agent_hub.events.views` is the one mechanism of the three lists of one table; `agent_hub.audit.query.account_statement` reads its four indexes backwards for `oldest`.
- `log_query_wg` and `step_confirmation_open` are read forwards or backwards.
- `invite_platform_order` and `invite_platform_by_order` hold the whole order of the invitations, the ID included, so a page reads at most its 250 rows also when many were made at one moment.
  They replace `invite_platform` and `invite_platform_by`, which hold the time alone (`20261230061048_invite_platform_order`, `20261230061049_invite_platform_replaced`).
- Tests: `tests/platform/hub/events/test_views.py`, `tests/platform/hub/audit_api/test_list.py`, the timing in `tests/platform/hub/events/test_totals_timing.py`.

## Fixtures

- `workgroup-logs.request`: `valid/view.json`, `invalid/outcome-unknown.json`, `invalid/search-blank.json`, `invalid/search-control-character.json`.
- `me-step-confirmations.request`: `valid/view.json`, `invalid/sort-unknown.json`, `invalid/search-control-character.json`.
- `platform-invites-list.request`: `valid/view.json`, `invalid/sort-state.json`, `invalid/search-control-character.json`.
- `me-audit.request`: `valid/oldest.json`, `invalid/sort-action.json`, `invalid/sort-with-credential.json`.
