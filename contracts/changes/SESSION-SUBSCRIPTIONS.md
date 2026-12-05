# SESSION-SUBSCRIPTIONS – contract changes

Decision: ADR-103 section 5 (change of 2026-12-04: which Claude subscription served each session, with every detail).
All changes are additive (ADR-027 section 3): an older client ignores the new fields, an older hub sends none.

## API (`api/`)

- `objects.json`: new `session_subscriptions {access, current: {subscription_id, owner_id, primary}|null, served:
  [{subscription_id, owner_id, primary, first_at, last_at, requests, input_tokens, output_tokens, cache_read_tokens,
  cache_write_tokens, tokens, token_share}], unattributed_tokens}`.
- `session-get.response.json`: optional `subscriptions` (`session_subscriptions`).
- `task-consumption.response.json`: every session row adds the optional `subscriptions` (`session_subscriptions`).
- `subscriptions-usage.request.json`: optional `session` and `task` (UUIDs).
- `subscriptions-usage.response.json`: every person adds `by_session` (at most 500 `session_use {session_id,
  task_id|null, readable, wg_id|null, org_id|null, first_at, last_at, requests, input_tokens, output_tokens,
  cache_read_tokens, cache_write_tokens, tokens}`, the latest use first; `wg_id` and `org_id` only where `readable`)
  and `by_session_truncated: true` when more were cut.
- `current` of `session_subscriptions` is null for a session that has ended.

## Fixtures (`fixtures/api/`)

- `session-get.response`: valid `subscriptions`, `subscriptions-none`; invalid `subscriptions-share-above-one`,
  `subscriptions-extra-field`, `subscriptions-current-without-owner`.
- `task-consumption.response`: valid `subscriptions`; invalid `subscriptions-negative-tokens`.
- `subscriptions-usage.request`: valid `session-and-task`; invalid `session-not-uuid`.
- `subscriptions-usage.response`: valid `by-session`; invalid `by-session-truncated-false`,
  `by-session-without-readable`.

No outbox, audit or device-state change: the runner keeps sending `usage.subscription_id`; it now names the pool entry
of a session whose binding was dropped as well.
