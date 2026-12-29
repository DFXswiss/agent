# SUBSCRIPTION-LOGOUT-BY-ID-SAID – the write by ID says that the login ended

The decision is [ADR-1882](../../docs/platform/adr/1882-review-2-prefers-the-accepted-second-program-model.md), "The login of the own sessions moves for both programs", point 6.
ADR-027 section 2: additive, on top of [SUBSCRIPTION-LOGOUT-SAID](SUBSCRIPTION-LOGOUT-SAID.md), for both subscription kinds.

## Changed

- `PUT /v1/subscriptions/{id}` takes the optional field `logout` with the one value `true`: the new version of the subscription holds no login any more.
  The hub then continues no waiting task, neither the owner's nor a hosted orchestrator of the owning organization, whoever the record's `use` names.
  It ends no used-up mark and no block, as before.
  It keeps the version that ended the login, as for the write by kind.
- The field is `400 params_invalid` with `expected_version` 0 and with `same_login`.
- `address` keeps its meaning with it: it names the account anew.
- Without `logout` and without `same_login` a new version stays a login, as before.

## Compatibility

- An older hub refuses the field (`400 request_invalid`, pointer `""`); the web and the agent tool write once more without it, and the hub takes the logout for a login, as before.
- An older client sends no `logout`, and its logout counts as a login, as before.
- No device writes a logout: the requests of the runner do not change.

## Fixtures

- `api/subscription-put.request`: `valid/logout.json` and `invalid/logout-false.json`.
