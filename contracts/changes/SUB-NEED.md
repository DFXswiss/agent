# SUB-NEED – contract changes

ADR-027 section 3 (additive).
Decision of 2026-12-01: a subscription never stays "not readable"; what it needs is
named, renewed by the platform where it can, otherwise asked of its owner (05-runner.md section 10.6a).

## API
- `GET /v1/me/subscriptions` (`objects.json#/$defs/subscription_row`): new optional `need` (`subscription_need`:
  `cause`, `blocker`, `since`; null when the subscription needs nothing).
- `GET /v1/device/state` (`api/device-state.response.json`): `subscriptions.api` 4 - the hub accepts `quota.need`.
- Notifications (`objects.json#/$defs/notification_row`): new kind `subscription.attention`, account-level (no org),
  `ref` = `<blocker>:<subscription record ID>:<cause>`.

## Outbox (`outbox/objects.json`)
- `quota` (both forms): new optional `need` (`quota_need`: `cause`, `blocker`), sent only to a hub with
  `subscriptions.api >= 4`; a report without it clears a stored need.
