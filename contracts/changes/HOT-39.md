# HOT-39 – contract changes

ADR-027 section 3 (additive). Decision: ADR-081 section 8 (no own subscription of an account that is already an
organization's subscription).

## Errors (`enums/error-codes.json`, `common.json`)
- New hub code `subscription_duplicate_account` (409): the uploaded Claude login belongs to an account that is already
  a subscription of one of the caller's organizations; nothing is stored.

## API
- `PUT /v1/me/credentials/{kind}` (`api/me-credential-put.request.json`): new optional `account_ref` (hex SHA-256 of
  `claude-account:` and the lower-case account UUID of the provider's profile endpoint), only for kind
  `claude_subscription`.
- `GET /v1/me/subscriptions` (`objects.json#/$defs/subscription_row`): new optional `duplicate` (boolean).
- `GET /v1/device/state` (`api/device-state.response.json`): `subscriptions.api` 3 and the new optional
  `subscriptions.duplicates` (owner IDs whose own subscription the runner skips).

## Outbox (`outbox/objects.json`)
- `quota` (windows form): new optional `account_ref`, sent only to a hub with `subscriptions.api >= 3`.
