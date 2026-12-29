# SUBSCRIPTION-LOGOUT-SAID – the write by kind says that the login ended

The decision is [ADR-1882](../../docs/platform/adr/1882-review-2-prefers-the-accepted-second-program-model.md), "The login of the own sessions moves for both programs", point 6.
ADR-027 section 2: additive, on top of [SUBSCRIPTION-LOGINS-CONTINUE](SUBSCRIPTION-LOGINS-CONTINUE.md), for both subscription kinds.

## Changed

- `PUT /v1/me/credentials/{kind}` takes the optional field `logout` with the one value `true`: the new version of the owner's primary subscription holds no login any more.
  The hub then continues no waiting task and ends no used-up mark, no block and no stored address.
  It decides the access of the owner's live sessions again.
  It keeps the version that ended the login, so a session that fails after the logout, or an attempt that still waited, does not take it for a login; the next login ends that.
  A logout by ID (`PUT /v1/subscriptions/{id}`) says the same word since [SUBSCRIPTION-LOGOUT-BY-ID-SAID](SUBSCRIPTION-LOGOUT-BY-ID-SAID.md).
- The field is `400 params_invalid` for a kind that is no subscription, with `expected_version` 0, with `same_login` and with `account_ref`.
- `address` stays required with it.

## Compatibility

- An older hub refuses the field (`400 request_invalid`, pointer `""`); the web and the agent tool write once more without it, and the hub takes the logout for a login, as before.
  That is why a logout still brings the `address`.
- An older client sends no `logout`, and its logout counts as a login, as before.

## Fixtures

- `api/me-credential-put.request`: `valid/logout.json` and `invalid/logout-false.json`.
