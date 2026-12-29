-- 20261229114500_quota_whole_at: the newest complete reading of a subscription, and the time of each of its windows
-- requires: 0033_subscriptions
--
-- A device that polls the usage of a subscription reports every window the provider has; the central model relay
-- reports those an answer named in its headers, only a part. A complete reading ends the windows it does not name, a
-- partial one none, a refusal all of them, and the reports arrive in any order (`agent_hub.subscriptions.order`). So
-- the hub keeps the time of the newest complete reading or refusal (`whole_at`) wherever a reading is kept.
-- `hub.quota_snapshot` has the time of each window in its row; `hub.subscription_quota` keeps all windows in one row,
-- and `windows_at` their times ({window: time}).
--
-- The columns are nullable without a default: no stored row is rewritten. Null `whole_at` means that no complete
-- reading is known, null `windows_at` that every window is of `fetched_at`; both hold for every row of before. The
-- previous hub code starts on this schema and neither reads nor writes the columns: after a rollback a value it left
-- behind is older than the row, and the next complete reading under this code replaces it.
--
-- The history triggers of both tables name the columns whose change keeps a version (`hub.keep_row`), and these are
-- none of them: they change with every reading and say nothing the kept windows do not.

ALTER TABLE hub.quota_snapshot ADD COLUMN whole_at timestamptz;
ALTER TABLE hub.subscription_quota ADD COLUMN whole_at timestamptz, ADD COLUMN windows_at jsonb;
