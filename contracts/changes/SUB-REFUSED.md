# SUB-REFUSED – contract changes

ADR-027 section 3, additive.
A subscription the provider refuses (a `blocked` limit of the hub, a `401`/`403`, ADR-818 section 6) ends only with a new login, so its owner must act; the hub names it as such once for every client (owner rule 2026-12-10: no client infers a state).

- `api/objects.json` `subscription_need`: `cause` may be `provider_refused`, with `blocker` `manual` and `since` the time of the first block that holds.
  The hub derives it for a record without a need of its measuring device while the block holds (a further record by its ID, the primary record by its owner's key), and never stores it: it ends with the block (a new version of the record).
  A stored need of the measuring device wins; `provider_refused` wins over `unreadable`.
  The tile "Needs a decision" (`subscription_requests` of `api/me-attention-summary.response.json`) counts such a record, as every need with a blocker.
  A client of an older release that does not know the value shows it as an unknown need.
- `api/subscriptions-summary.response.json`, `$defs/preview`: every item of `held` (in `preview` and `ahead`) carries `subscriptions`, the keys of the subscriptions behind its reason as `subscriptions[].key` names them, in the order of the rows; `count` equals their number.
  The field is optional: an answer of an older hub has none.

The fixture `fixtures/api/subscriptions-summary.response/valid/fixed-readings.json` holds no held subscription and stays as it is.
