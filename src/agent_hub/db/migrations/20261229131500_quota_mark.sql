-- 20261229131500_quota_mark: which stored times of a subscription's reading belong to its stored windows
-- requires: 20261229114500_quota_whole_at
--
-- `whole_at` and `windows_at` say when the windows of a reading were observed. A hub from before them, which runs again
-- after a rollback, writes the windows and leaves these times as they are, so a later hub could not tell a time that
-- belongs to the windows from one that is left over, nor a row of that hub from one of which only partial readings are
-- known (both have a null `whole_at`). So every row now names the state it was written with: `mark` is the SHA-256 (hex)
-- of the windows and all their times (`agent_hub.subscriptions.order.mark_of`), the same in every row of an owner in
-- `hub.quota_snapshot`. A row whose mark is null or not that of the rows found is one of another hub: its windows are
-- one whole reading of the time of the newest one, whatever `whole_at` and `windows_at` say.
--
-- The columns are nullable text without a default: no stored row is rewritten, and every row of before reads as one
-- whole reading, which is what the hub before kept. The previous hub code starts on this schema and neither reads nor
-- writes them. A refused row of `hub.subscription_quota` has none: its `fetched_at` is the newest refusal.
--
-- The history triggers of both tables name the columns whose change keeps a version (`hub.keep_row`), and `mark` is
-- none of them, as `whole_at`: it says nothing the kept windows do not.

ALTER TABLE hub.quota_snapshot ADD COLUMN mark text;
ALTER TABLE hub.subscription_quota ADD COLUMN mark text;
