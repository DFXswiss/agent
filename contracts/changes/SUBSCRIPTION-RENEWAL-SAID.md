# SUBSCRIPTION-RENEWAL-SAID – a device says that the provider renewed the login it writes

The decisions are [ADR-092](../../docs/platform/adr/092-full-subscription-login-and-renewal-on-the-device.md) section 2 and [ADR-1882](../../docs/platform/adr/1882-review-2-prefers-the-accepted-second-program-model.md), "The login of the own sessions moves for both programs".
ADR-027 section 2: additive, on top of [SUBSCRIPTION-LOGINS-CONTINUE](SUBSCRIPTION-LOGINS-CONTINUE.md), for both subscription kinds.

## Changed

- `PUT /v1/device/subscriptions/{id}` and `PUT /v1/device/credentials/{owner}/{kind}` with `renewal` take the optional field `renewed` with the one value `true`: the provider gave the device this login for the refresh token of the stored one.
  The hub then ends the claims on that login which other devices made before the writer's.
  Beside `request_id` or `address`, or without `renewal` at the second route, it is `400 request_invalid`, pointer `/renewed`.
- The item of a subscription transfer is `409 conflict` with the reason `in_use` for a claimed renewal only while the device of the claim may write for the owner.
- An item after which the record serves someone it did not serve before continues the tasks that wait for an access and that it then serves.
  Its repeat continues none.
- A limit an older runner reported of a person's own subscription (`quota.limited`) goes with that record when it becomes a further one or leaves the person.

## Compatibility

- An older hub refuses `renewed` (`400 request_invalid`, pointer `""`); the runner writes once more without it.
- An older runner sends no `renewed`: the claims of other devices stay as before, for at most 7 days.
- Answers keep their fields.

## Fixtures

- `api/device-subscription-put.request` and `api/device-credential-put.request`: `valid/renewed.json` and `invalid/renewed-false.json` each.
