# SUB-REFUSED – contract changes

ADR-027 section 3, additive.
A subscription the provider refuses (a `blocked` limit of the hub, made by a `401`/`403` of a session on it, ADR-818 section 6) is not usable while the block holds: the block of a record ends with a new version of the record, which a new login stores.
The block of a further record also ends when a reading or an answered request shows its current version works after the block, unless the block is confirmed (ADR-818 section 6, amendment 2026-12-14).
The hub names that need itself, once for every client (owner rule 2026-12-10: no client infers a state).

- `api/objects.json` `subscription_need`: `cause` may be `provider_refused`, with `blocker` `manual` and `since` the time of the first block that holds.
  The hub derives it in `GET /v1/me/subscriptions` while the block holds: for a further record by its record ID, for the primary record by its owner's key.
  It is never stored, so it ends with the block: a further record's with a new version of the record or, unless the block is confirmed, a reading or an answered request that shows its current version works after the block; the primary record's when its owner stores it again.
  A stored need of the measuring device wins over it, and it wins over the derived need `unreadable`.
  The tile "Needs a decision" (`subscription_requests` of `api/me-attention-summary.response.json`) counts such a record when it verifies, as every need with a blocker.
  A web client of an older release drops a need whose `cause` is not in its `NEED_CAUSES` (its parser returns null): it shows the record without a need and leaves it out of the list of those waiting for a login, while the hub's tile counts it.
  An agent tool of an older release accepts any `need` object and lists the record as `login_needed` with that cause.
- `api/subscriptions-summary.response.json`, `$defs/preview`: every item of `held` (in `preview` and `ahead`) carries `subscriptions`, the keys of the subscriptions behind its reason as `subscriptions[].key` names them, in the order of the rows.
  `count` equals their number.
  The field is optional in the schema: an answer of an older hub has none.
  A web client of an older release keeps only `reason` and `count` of an item.
  An agent tool of an older release passes the items on in `not_recovering` as they are and names only the counts in its line.
- `api/subscriptions-summary.response.json`: beside `at` the answer carries `owner_requests {count, subscriptions}`, once for both variants: the keys of the subscriptions that ask the caller to act, as `subscriptions[].key` names them, in the order of the rows, and their number (`summary.owner_keys`).
  They are every own record the hub verifies whose `need` names a blocker, `provider_refused` included, and every token file of the answer that cannot be read; a subscription of another owner never asks the caller.
  The figure "Action needed" of the page is the number of the page's rows whose key the hub names there, and its list "Waiting for your login or check" (with the full list `/subscriptions/all?waiting=1` beyond its thirteen rows) shows exactly those rows.
  `subscription_requests` of `api/me-attention-summary.response.json` counts by the same rule, without the keys of the sealed names, so there a token file is never taken for the record of its name: an unreadable token file named like one of the caller's records, which the page folds into that record, counts on its own in the home tile, and the two numbers then differ.
  The field is optional in the schema: an answer of an older hub has none, and the web client then takes the rows whose status asks their owner, as before.
  A web client of an older release does not read the field: its figure and its list stay the rows whose status asks their owner, with at most three of them in the open and the others in the closed list.
  An agent tool of an older release does not read it.
  The agent tool of this release prints it in `subscriptions summary` as `owner_requests` (the hub's `count` and each key named, with `next` as in `not_recovering`) and as the line "Action needed: n (names)", which `subscriptions list` carries as well; a malformed field is `response_invalid`.
  The answer carries `owner_requests` also when the request asked for one variant (`variant`, SUB-VARIANT), the same as in the answer with both.

The fixture `fixtures/api/subscriptions-summary.response/valid/fixed-readings.json` holds no held subscription; the hub's test writes it again with `owner_requests`, which names none of its subscriptions.
