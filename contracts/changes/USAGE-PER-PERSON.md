# USAGE-PER-PERSON – contract changes

ADR-027 section 3 (additive), [ADR-103](../../docs/platform/adr/103-subscription-usage-per-person.md) section 7. The
owner's decision of 2026-12-11 on the page "Who used how much": "diese darstellung macht überhaupt keinen sinn, ich will
wissen welcher mitarbeiter wieviel kontigent verbraucht hat, von welchem abo er es verbraucht hat ist absolutes
detail".
The hub computes the use per person across subscriptions (owner rule of 2026-12-10: nothing is computed in
the browser).

## API (`api/INDEX.json`, section 4.8 of 03-api.md)

- `api/subscriptions-usage.response.json` gains the required `people` (at most 10000 `person_overall`) and
  `people_total`:
  - `person_overall`: `user_id`, the sums of `requests` and the four token counts over the entries the person is
    listed in, `tokens`, `sessions` (distinct sessions of the person on the rows the caller sees), `quota_percent` -
    consumption in percent of one subscription's quota: the sum of the person's `estimated_percent` over the
    subscriptions with a measured window (100 = one full window of one subscription; null without one, always for
    `range`) -, `quota_share` (over everybody's `quota_percent`; null with `quota_percent` null), `token_share` (over
    the tokens of everybody listed) and `subscriptions` (at least one `person_subscription` with `subscription_id`,
    `tokens`, `token_share` and `estimated_percent`, the largest estimated share first).
    Order: `quota_percent`
    descending (null last), tokens descending, user ID.
  - `people_total`: `people`, the sums of the counts, `sessions` (distinct over everybody) and `quota_percent` (the
    sum; null when nobody has one).
- The entries of `subscriptions` are unchanged.

## Fixtures (`fixtures/api/`)

- `subscriptions-usage.response`: `people` and `people_total` added to every valid fixture; new valid `people-across`
  (a person on two subscriptions, one of them shared, and an agent); new invalid `missing-people`,
  `quota-share-above-one`, `person-without-subscriptions`.

## Audit

Unchanged (`read.me.subscriptions.usage`).

No event, outbox or device-state change.
