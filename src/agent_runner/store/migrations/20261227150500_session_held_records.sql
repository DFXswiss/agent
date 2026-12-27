-- 20261227150500_session_held_records: the subscription records a session's requests may have been served by (ADR-103)
--
-- `runner.session.held_records`: every subscription record a credential of the session was opened from or, in the relay
-- form, its access orders named (`model.served.note`, written before the credential goes out), so the usage record of a
-- guest that does not name the record can be attributed while the session held exactly one, also after a restart of the
-- daemon, and a record the session never held is not taken from a guest. Besides record IDs it holds the marks `none`
-- (an access without a subscription record), `unknown` (a record this device cannot name) and `relay` (the relay form).
-- It never holds a secret. A new session starts with the empty list; NULL: a session from before this migration, whose
-- earlier records are not known. Additive, no rewrite of the table.
ALTER TABLE runner.session ADD COLUMN held_records text[] NULL CHECK (cardinality(held_records) <= 40);
ALTER TABLE runner.session ALTER COLUMN held_records SET DEFAULT '{}';
