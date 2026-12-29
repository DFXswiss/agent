-- 20261229080600_quota_unreadable_refused_at: the newest refused reading beside the first one in a row
-- requires: 0016_quota_unreadable
-- requires: 20261212095639_row_history_bumps
--
-- `hub.quota_unreadable.since` is the start of the refusal of a reading that is kept with its owner. The time of the
-- newest refusal was kept nowhere, so a reading that worked but arrived late could not be told from one after every
-- refusal. `refused_at` keeps that time, as `hub.subscription_quota.fetched_at` does beside `unreadable_since`, and both
-- tables follow one rule (`agent_hub.subscriptions.order`).
--
-- The column is nullable without a default: no stored row is rewritten. Null means that the refusal of `since` is the
-- newest one known, which holds for a row of before until its next refusal. The previous hub code starts on this schema
-- and neither reads nor writes the column: a row it creates has null, a further refusal under it changes nothing, and a
-- reading that worked deletes the row under either.
--
-- The history trigger names the column as a bump column: a further refusal that moves this time alone keeps no version,
-- as for `hub.subscription_quota`. Every other change and every removed row is kept as before.

ALTER TABLE hub.quota_unreadable ADD COLUMN refused_at timestamptz;

DROP TRIGGER quota_unreadable_history ON hub.quota_unreadable;
CREATE TRIGGER quota_unreadable_history AFTER UPDATE OR DELETE ON hub.quota_unreadable
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'owner_id', 'owner_id', '', '', '', 'refused_at');
