# LISTS-VIEWS – the hub orders, searches and filters four list pages

The owner's rule: only a page whose single purpose is a list has no limit of entries, and it has a search, filters and an order (`docs/platform/spec/06-web.md` section 12.3c).
A browser may do that only over a list it has read to its end, so the hub does it by stored values (KONZEPT E-101).

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameters gets exactly the answer of before.

## Changed

- `api/workgroup-logs.request.json` (`GET /v1/workgroups/{wg}/logs`): optional `sort` and `outcome` (`running`, `ok`, `params_invalid`, `upstream_error`, `timeout`).
- `api/me-step-confirmations.request.json` (`GET /v1/me/step-confirmations`): optional `sort`.
- `api/platform-invites-list.request.json` (`GET /v1/platform/invites`): optional `sort`.
- `api/me-audit.request.json` (`GET /v1/me/audit`): optional `sort`, not together with `credential`.
- No response of these gets a new field; the descriptions of `total` name the answers that hold it.
  The row of a log query and of an invitation has a name (`$defs/query`, `$defs/invite`), for the searches answer the same one.

## New

- `POST /v1/workgroups/{wg}/logs/search` (`workgroup-logs-search`, `wg:read`): the log queries whose LogQL text holds `q`, with `outcome` only those of it.
- `POST /v1/me/step-confirmations/search` (`me-step-confirmations-search`, `user`): the open confirmations whose method, route or target holds `q`.
- `POST /v1/platform/invites/search` (`platform-invites-search`, `platform:inviter`): the invitations whose ID holds `q`.
- Each takes `{q, sort?, before?, limit?}` and answers one page of the `GET` beside it, `next_before` included and without a `total`.
  It reads only: it stores nothing but the write log's row of its key.

## Meaning

- `sort` is `newest`, the order of the list without it, or `oldest`, the same order the other way round.
- `q` is a text of 1 to 128 characters that is not of spaces alone and holds no control character (U+0000 to U+001F, U+007F to U+009F); the pattern of the contracts and the hub take the same texts.
  A row fits when one of the named columns holds it, whatever its case.
- `sort` and `outcome` ask for a page: `next_before` is there, and `limit` is 50 without one, as in a search.
- A cursor belongs to its order, search and filter; with any other it is `400 request_invalid` at `/before`.
  With `sort`, also with `newest`, a cursor of the account audit belongs to its time window (`from`, `to`) as well.
  A request without `sort` keeps the cursor of before; such a cursor does not say of which window it is, so a request with `sort` refuses it.
- A malformed value is `400` at the name of the parameter.
  So is an explicit null for `before` or `outcome` in the body of a search: a cursor of null would begin the list again, and an outcome of null would take the filter away.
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

- A search text may name a person, and a hub of before writes the address of every request, its query included, into the log of its process.
  So the text of a search travels in the body of a signed request, as the tags of `POST /v1/me/pr-involvement` do: the signature covers the body, and no hub logs it.
  A header would not do: `agent-request-v1` covers none beside its own.
- The rows of the write log hold the method and the route, never the body.
- uvicorn's own line of a request no longer names the query of any request either (`agent_hub.cli.WithoutQuery`), for the search texts of the fleet and the device lists.

## Compatibility

- An older client works with a newer hub: it sends none of them.
- An older hub refuses `sort` and `outcome` with `400 request_invalid` and a search with `404 not_found`: it runs nothing, and its log names the path alone.
  So it can neither log the text nor pass its whole list off as the hits of the search.
- The web client then reads the list as before and shows neither an order nor a search.
  It never remembers that a hub knows them, so this holds for a hub that is rolled back while the page is open.

## Hub

- `agent_hub.events.views` is the one mechanism of the three lists of one table; `agent_hub.audit.query.account_statement` reads its four indexes backwards for `oldest`.
- `log_query_order` (`20261230094238_log_query_order`) and `step_confirmation_open` are read forwards or backwards and hold the whole order, so a page of a search reads its 250 rows and no other.
  `log_query_wg`, which lacks the attempt, stays for the previous hub code; a later migration drops it.
- `invite_platform_order` and `invite_platform_by_order` (`20261230061048_invite_platform_order`) hold the whole order of the invitations, the ID included, so a page reads at most its 250 rows also when many were made at one moment.
  `invite_platform` and `invite_platform_by`, which hold the time alone, stay for the previous hub code; a later migration drops them.
- The write log's row of a search waits in `hub.audit_read_wait` while another transaction holds the audit lock (`20261230061049_audit_wait_list_search`), so no search waits for it.
- Tests: `tests/platform/hub/events/test_views.py`, `tests/platform/hub/platform/test_invites.py`, `tests/platform/hub/loki/test_release.py`, `tests/platform/hub/audit_api/test_list.py`, the timing in `tests/platform/hub/events/test_totals_timing.py`.

## Fixtures

- `workgroup-logs.request`: `valid/view.json`, `invalid/outcome-unknown.json`, `invalid/search-in-the-address.json`.
- `me-step-confirmations.request`: `valid/view.json`, `invalid/sort-unknown.json`, `invalid/search-in-the-address.json`.
- `platform-invites-list.request`: `valid/view.json`, `invalid/sort-state.json`, `invalid/search-in-the-address.json`.
- `me-audit.request`: `valid/oldest.json`, `invalid/sort-action.json`, `invalid/sort-with-credential.json`.
- The requests of the three searches: `valid/text-alone.json`, `valid/page.json`, `invalid/without-text.json`, `invalid/limit-text.json`, `invalid/limit-over-200.json`, `invalid/search-blank.json`, `invalid/search-control-character.json`, `invalid/before-null.json`, of the log queries also `invalid/outcome-null.json`.
- Their responses: `valid/page.json`, `valid/window-without-a-hit.json`, `invalid/total.json`, `invalid/without-next-before.json`.
