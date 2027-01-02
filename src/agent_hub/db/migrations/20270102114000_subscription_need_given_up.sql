-- 20270102114000_subscription_need_given_up: since when the platform no longer logs a subscription in by itself
-- requires: 20261227164000_subscription_owner_address
--
-- 05-runner.md section 10.6a, 02-data-model.md section 2.7. After its last own login of a record the device makes none
-- any more, but the need kept its blocker and its start, so nobody could tell a login that is still tried again from one
-- that is given up.
--
-- - `given_up_at`: when the last own login of the platform ended, as the newest report of the need names it; NULL while
--   the platform still tries, and for a need without an own login of it.
--
-- No row changes: the next report of a need sets it. The previous hub code runs on this schema: it never names the
-- column, and it does not take the time from a device either.

ALTER TABLE hub.subscription_need ADD COLUMN given_up_at timestamptz NULL;
