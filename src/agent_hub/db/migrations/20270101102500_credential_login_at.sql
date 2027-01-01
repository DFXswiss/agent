-- 20270101102500_credential_login_at: since when a stored record holds the login it holds
-- requires: 20261229090909_credential_ended_version
--
-- ADR-4686 section 3, 02-data-model.md section 2.7. `updated_at` is the time of every write of a record, also of one
-- that keeps its login: a new name, a new key, a transfer. A task that waits for a renewed login took such a write for
-- the renewal: it was continued on the refused login, and the person who can renew it was told once more.
--
-- - `login_at`: when the login was written that the record holds, carried along by every write that keeps it. It counts
--   while `login_kept_version` is the record's `version`; otherwise the last write is the login's, and `updated_at` is
--   its time.
-- - `login_kept_version`: the version of the newest write that kept the login; NULL without one.
--
-- No row changes: which writes before this migration kept the login is not known, and nothing is made up. The previous
-- hub code runs on this schema: it never names the columns, and a write of it raises `version` alone, so it counts as a
-- login, as it did before.

ALTER TABLE hub.credential
  ADD COLUMN login_at timestamptz NULL,
  ADD COLUMN login_kept_version integer NULL CHECK (login_kept_version >= 1);
