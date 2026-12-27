# The organization's subscription list names the checks not made yet

`GET /v1/orgs/{org}/subscriptions` makes no signature check in its request (ADR-1882, "Built: a limit per program" point 7).

- `api/org-subscriptions.response.json`: the new optional field `unchecked {count,subscriptions}` names the subscriptions whose signature check the hub has not made yet, at most 401.
  This hub always sends it; it is empty when every check is made.
  None of these subscriptions is in `owner_requests`, and none counts as verified: whether one waits for an admin's login is not known in that answer.
  The hub makes the checks right after the answer, and the next read names the outcome.
  An answer with `unchecked` always has `owner_requests` beside it, which the schema requires; that no subscription is in both is a rule the schema cannot state.
  The web client never shows a subscription named in `unchecked` as waiting, and both clients refuse a malformed `unchecked` as they refuse any other malformed answer.
  Malformed is every form the schema refuses, so a hub may send a further field inside `unchecked` only once no client that refuses it is in use.
- No other field changes, and no other route names `unchecked`; since PR-3381 two routes of a person name it as a number ([PR-3381.md](PR-3381.md)).

Roll-out: the hub first, then the agent tool and the web client, in any order.

- An older web client ignores the field: a waiting subscription whose check is open is missing from its list "Waiting for your login or check" until the next read, while the tile "Needs a decision", which checks itself, counts it already (since PR-3381 the tile leaves it out until its check is made as well).
- An older agent tool ignores the field and lists every subscription as before, because it opens and checks each record itself; it does not name the open checks.
- A newer client with an older hub gets no field and shows no open check: that hub makes every check in the request.
- The runner does not read this route.
- After a rollback of the hub the field is gone and the checks are made in the request again; nothing is stored, so nothing is left behind.
