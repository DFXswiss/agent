# USAGE-SERVED-BY – contract changes (usage counts for the subscription that served the request)

ADR-027 section 3 (additive).

## Guest (guest change `USAGE-SERVED-BY`)

- `guest/session-credential.request.json`, direct form: the optional `subscription_id`, the ID of the subscription record the credential was opened from, null for an access without a record (a token file, a key).
  The runner sends it only to a guest with the change (`src/agent_guest/contract_changes/USAGE-SERVED-BY.json`, `guest_features.SERVED_BY`); an older guest refuses unknown fields.
  It is absent when the runner does not know the record.
  The relay form does not change: the relay follows the session's newest order under one grant, so its answer names the record of each request in the header `x-agent-subscription-id`, `none` for an access without a record.
  A guest with the change keeps that header back from the program; the gateway of an older guest does not know it and passes it on (a record ID, no secret).
  The relay drops one of the provider, and names none in an answer to a placed test run, whose program calls the relay without a gateway.
- `guest/journal/record.json`, `body_usage`: the optional `subscription_id`, the record that served this very request, null when the access has none.
  The runner names it in the outbox item `usage` instead of the subscription the session runs on when the record is processed.
  It takes a named record only when the session held it, as far as the runner knows the whole set (`runner.session.held_records`).
  A record without the field comes from an older guest or relay, or its answer was not known: the runner names the session's record while the session held exactly one, else none.
- Fixtures: `fixtures/guest/session-credential.request/valid/subscription-id.json`, `valid/subscription-id-null.json`, `invalid/subscription-id-malformed.json`, `invalid/relay-subscription-id.json`,
  `fixtures/guest/journal/usage/valid/subscription-id.json`, `valid/subscription-id-null.json`, `invalid/subscription-id-malformed.json`.

## Hub

- `api/device-state.response.json`: `subscriptions.usage_unknown`, the constant true, sent by every hub of the change; absent from an older hub.
- `outbox/objects.json`, `body_usage`: the optional `subscription_unknown`, the constant true, beside `subscription_id` null: a subscription the runner cannot name may have served the request.
  The hub then keeps the access kind `unknown` in `hub.token_usage` instead of the one it derives from `access_origin`, which is what the session runs on when the record is processed.
  The runner sends it only towards a hub with `subscriptions.usage_unknown`; the charge follows `access_origin` as before.
- The runner version rises by the raise file `runner_raises/PR-3329.json` of both packages (kind `rule`); the minimum runner version stays.
- Fixtures: `fixtures/outbox/usage/valid/subscription-unknown.json`, `invalid/subscription-unknown-false.json`, `invalid/subscription-unknown-null.json`,
  `fixtures/api/device-state.response/valid/subscriptions-usage-unknown.json`, `invalid/subscriptions-usage-unknown-false.json`.
