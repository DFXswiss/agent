# SUB-OVERVIEW-COUNTS – contract changes

ADR-027 section 3, additive.
The overview `/subscriptions` and the start page show how many subscriptions there are, how many ask the reader to act and how many a total leaves out for which reason.
The hub counts them, once for every client (rule E-58): the web client counted rows and keys itself and compared two counters of different rules.
No route, no parameter and no statement of the database is new: the hub counts rows it reads for the same answers anyway.

- `api/subscriptions-summary.response.json`, every `section` and every one of its `groups`:
  - `total`: how many subscriptions it holds, the number of its `subscriptions`;
  - `asking`: how many of them ask the caller to act, by the rule of `owner_requests`;
  - `left_out {unverifiable, unmeasured, unreadable, no-figure}`: how many of them its headline leaves out, per reason as `subscriptions[].left` names it.
- `api/subscriptions-summary.response.json`, every variant (`general`, `fable`): `total`, the number of its `subscriptions`.
- `api/me-attention-summary.response.json`: `org_subscription_requests`, the part of `subscription_requests` that is the organizations' the caller administers (ADR-1892); 0 while the switch `org_subscriptions` is off and for a caller who administers none.
  The rest of `subscription_requests` is the caller's own, where an unreadable token file counts by itself, while the summary folds one named like a record of the caller into that record.
  So the difference between `subscription_requests` and the `count` of `owner_requests` says nothing about the organizations, and no client derives anything from it.

Every field is optional in the schema: an answer of an older hub has none.
The web client then shows the links to the list and to the organizations' subscriptions without a number and no warning, and leaves out the numbers it does not know; it counts nothing in their place.
A web client or an agent tool of an older release does not read the fields and works as before.

The fixtures `fixtures/api/subscriptions-summary.response/valid/fixed-readings.json` and `second-program.json` and those of `me-attention-summary.response` carry the fields; `shared.json` stays the answer of a hub without them.
