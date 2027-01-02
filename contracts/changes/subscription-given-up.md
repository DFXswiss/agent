# SUBSCRIPTION-GIVEN-UP – since when the platform no longer logs a subscription in by itself

ADR-027 section 2: additive, behind a field of the device state.
The blocker `login_failed` stands both for a login the platform still tries again and for one it gave up; the new time tells them apart.

## Added

- `outbox/objects.json`: the optional `given_up_at` of `quota.need`: when the platform's last own login of the record ended, once the device makes none any more.
  It never stands beside `login_incomplete`.
  A time after the hub received the report counts as the time it received it.
- `api/objects.json`: the optional `given_up_at` of `subscription_need`, wherever the hub names a need.
- `api/device-state.response.json`: `subscriptions.given_up`, the constant `true` of every hub of this change.

## Compatibility

- An older hub: the runner sends no `given_up_at` to it.
- An older runner: its needs have no `given_up_at`, and the hub names none.
- An older web client or tool ignores the field.

## Fixtures

- `outbox/quota/valid/need-given-up.json` and `invalid/need-given-up-null.json`.
- `api/device-state.response/valid/subscriptions-given-up.json` and `invalid/subscriptions-given-up-false.json`.
- `api/subscriptions-list.response/valid/need.json`: the field.
