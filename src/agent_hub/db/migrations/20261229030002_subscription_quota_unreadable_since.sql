-- 20261229030002_subscription_quota_unreadable_since: since when the provider refuses the reading of a subscription
-- requires: 0033_subscriptions
--
-- `hub.subscription_quota` holds the newest reading of a subscription, also a refused one (`unreadable`), so its
-- `fetched_at` moves with every refusal. `unreadable_since` keeps the time of the first refused reading in a row; a
-- reading that worked clears it (`agent_hub.subscriptions.store`). The quotas of a user name it for every kind of
-- subscription, as `hub.quota_unreadable.since` does for a reading kept with its owner
-- (`agent_hub.models.own_quotas`).
--
-- The column is nullable without a default: no stored row is rewritten. A row refused before this migration has null
-- there, and its `fetched_at` counts as the start until the next reading writes one. The previous hub code starts on
-- this schema and neither reads nor writes the column, so no check binds the column to `unreadable`: a row it creates
-- has null there, and a row that is already there keeps the value it has. The limit of that: when that hub, after a
-- rollback, stores a reading that worked and then a refusal, the old start stays, and the refusal counts from it until
-- the next reading that worked.

ALTER TABLE hub.subscription_quota ADD COLUMN unreadable_since timestamptz;
