# USAGE-SERVED-BY – contract changes (usage counts for the subscription that served the request)

ADR-027 section 3 (additive).

## Guest (guest change `USAGE-SERVED-BY`)

- `guest/session-credential.request.json`, direct form: the optional `subscription_id`, the ID of the subscription record the credential was opened from.
  The runner sends it only to a guest with the change (`src/agent_guest/contract_changes/USAGE-SERVED-BY.json`, `guest_features.SERVED_BY`); an older guest refuses unknown fields.
  It is absent for an access without a record (a token file, a key).
  The relay form does not change: the relay follows the session's newest order under one grant, so its answer names the record of each request in the header `x-agent-subscription-id`.
  The guest never passes that header on, and the relay drops one of the provider.
- `guest/journal/record.json`, `body_usage`: the optional `subscription_id`, the record that served this very request.
  The runner names it in the outbox item `usage` instead of the subscription the session runs on when the record is processed.
  A record without it names no subscription: the session may have moved since, and nothing is guessed.
- Fixtures: `fixtures/guest/session-credential.request/valid/subscription-id.json`, `invalid/subscription-id-malformed.json`, `invalid/relay-subscription-id.json`, `fixtures/guest/journal/usage/valid/subscription-id.json`, `invalid/subscription-id-malformed.json`.
