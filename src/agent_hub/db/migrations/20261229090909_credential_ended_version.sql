-- 20261229090909_credential_ended_version: the version of a subscription record that ended its login
-- requires: 20261227164000_subscription_owner_address
--
-- ADR-1882 as amended on 2026-12-29, 02-data-model.md section 2.7. A logout seals the record of a subscription without
-- a token, which the hub cannot open. It is a new version like a login, so a session that reported its missing access
-- after the logout took the logout for a login and started one more attempt that no access could serve.
--
-- - `ended_version`: the version of the record that holds no login any more, because its owner logged out. While it is
--   the record's `version`, the record counts for no task that waits for an access. A later version that keeps the
--   login (a new name, a new key) moves it along; a login sets it NULL. NULL for every record there is: which of them
--   were logged out before this migration is not known, and nothing is made up.
--
-- No row changes. The previous hub code runs on this schema: it never names the column. A login it stores raises
-- `version` alone, which ends the mark; a logout it stores sets none, so that one counts as it did before.

ALTER TABLE hub.credential
  ADD COLUMN ended_version integer NULL CHECK (ended_version >= 1);
