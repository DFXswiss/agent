# Totals of the invitations, production logs, agent profiles and the account audit

Additive change of six reads, so that a page that shows at most ten rows of such a list names the hub's total beside
its one link to the whole list.

- `api/org-invites-list.request.json`: optional `kind` (`user`, `device`) and `state` (`open`: neither used nor revoked
  nor expired; `current`: also the used ones until their expiry).
  Both filter the rows and the `total` alike.
- `api/org-invites-list.response.json`, `api/platform-invites-list.response.json`, `api/workgroup-logs.response.json`,
  `api/me-audit.response.json`: optional `total`, present only when the request names `before` or `limit`.
  The account audit filtered by `credential` names none.
  It is counted in the statement of the rows; it does not depend on the cursor, but may change between two requests.
  It is bounded: the hub counts at most 10001 rows, so 10001 means more than 10000 (`maximum` 10001).
- `api/org-audit.response.json`: the same optional `total` for one list only, the decision history of a merge request: a page of the rows `pr.merge_request` of one `target`, filtered by nothing else than `wg`, `from` and `to`.
  This one is bounded at 1001, which means more than 1000 (`maximum` 1001), and absent when the history has more than 5000 rows and the newest 5000 hold fewer than 1001 the reader may read.
- `api/workgroup-agent-profiles.request.json`: optional `limit`, only the first profiles by name.
- `api/workgroup-agent-profiles.response.json`: optional `total`, present only with `limit`, every usable profile.

`api/workgroup-device-candidates.request.json` now says with a `pattern` that `search` holds no NUL.
The hub refuses one with `400 request_invalid` since it knows `search`, so nothing changes for a client.

An older client works with a newer hub: without the new parameters each route answers its rows as before, and `total` is
an unknown field an older client ignores.
A hub of before this change refuses `kind`, `state` and the `limit` of the profiles with `400 request_invalid`, so the
hub is released before a client that sends them.
