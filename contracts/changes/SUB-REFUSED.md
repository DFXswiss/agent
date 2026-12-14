# SUB-REFUSED – contract changes

ADR-027 section 3, additive.
A subscription the provider refuses (a `blocked` limit of the hub, made by a `401`/`403` of a session on it, ADR-818 section 6) is not usable while the block holds: the block of a record ends with a new version of the record, which a new login stores.
The hub names that need itself, once for every client (owner rule 2026-12-10: no client infers a state).

- `api/objects.json` `subscription_need`: `cause` may be `provider_refused`, with `blocker` `manual` and `since` the time of the first block that holds.
  The hub derives it in `GET /v1/me/subscriptions` while the block holds: for a further record by its record ID, for the primary record by its owner's key.
  It is never stored, so it ends with the block: a further record's with a new version of the record, the primary record's when its owner stores it again.
  A stored need of the measuring device wins over it, and it wins over the derived need `unreadable`.
  The tile "Needs a decision" (`subscription_requests` of `api/me-attention-summary.response.json`) counts such a record when it verifies, as every need with a blocker.
  A web client of an older release drops a need whose `cause` is not in its `NEED_CAUSES` (its parser returns null): it shows the record without a need and leaves it out of the list of those waiting for a login, while the hub's tile counts it.
  An agent tool of an older release accepts any `need` object and lists the record as `login_needed` with that cause.
- `api/subscriptions-summary.response.json`, `$defs/preview`: every item of `held` (in `preview` and `ahead`) carries `subscriptions`, the keys of the subscriptions behind its reason as `subscriptions[].key` names them, in the order of the rows.
  `count` equals their number.
  The field is optional in the schema: an answer of an older hub has none.
  A web client of an older release keeps only `reason` and `count` of an item.
  An agent tool of an older release passes the items on in `not_recovering` as they are and names only the counts in its line.

The fixture `fixtures/api/subscriptions-summary.response/valid/fixed-readings.json` holds no held subscription and stays as it is.
