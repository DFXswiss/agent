-- 20270101183042_quota_shown_at: when a reading last showed the hub that a subscription's login works
-- requires: 20261229131500_quota_mark
--
-- ADR-4686 section 3, 02-data-model.md section 2.8. `fetched_at` is the time of a device's clock. A reading taken
-- before a refusal by a device whose clock runs fast seemed to be one from after it: it passed for the proof that the
-- refused login works, continued the session and kept the notice from the person who can renew the login. `shown_at` is
-- the time of the newest reading that worked, never later than the time the hub received it.
--
-- The columns are nullable without a default: no stored row is rewritten. NULL means that the hub does not know when it
-- received the reading, as for every row of before, so that one proves nothing of a login; the next reading does. The
-- previous hub code starts on this schema and neither reads nor writes the columns: a time it leaves behind is one of
-- an earlier reading, never a later one.
--
-- The history triggers of both tables name the columns whose change keeps a version (`hub.keep_row`), and `shown_at` is
-- none of them, as `fetched_at`.

ALTER TABLE hub.quota_snapshot ADD COLUMN shown_at timestamptz;
ALTER TABLE hub.subscription_quota ADD COLUMN shown_at timestamptz;
