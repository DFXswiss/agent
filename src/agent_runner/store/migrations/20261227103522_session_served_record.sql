-- 20261227103522_session_served_record: the subscription record a session's access order names or was opened from (ADR-103, ADR-1882 amendment)
--
-- `runner.session.served_record`: the ID of the subscription record the last carried out access order of the session
-- names or was opened from (`model.served.keep`), so the usage of its requests names that record towards the hub - for
-- a session of a further agent program, which has no entry of the pool, and in the relay form, whose access key names
-- none. NULL: no order was carried out since this migration, a token file, or an access that is no subscription. It
-- never holds a secret.
ALTER TABLE runner.session ADD COLUMN served_record text NULL CHECK (char_length(served_record) <= 40);
