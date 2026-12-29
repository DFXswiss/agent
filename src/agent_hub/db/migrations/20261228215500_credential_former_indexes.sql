-- 20261228215500_credential_former_indexes: A late report of a subscription finds the record before the stored one by an index (ADR-1892)
-- transaction: none
-- requires: 20261227125214_credential_update_history
--
-- The hub asks for a device's report of a subscription whether it is about the record before the stored one
-- (`agent_hub.subscriptions.outcomes.of_former`). `hub.row_history` answers, and every renewal of a login keeps one row
-- there: through `row_history_sel` the question read every kept row of the owner, more with every renewal.
--
-- - `row_history_credential_former`: the credential records of an owner that were removed, moved to another owner or
--   were the primary one and are no more, in the order of their IDs, which the question asks for: no other index has
--   that order, so the database takes this one. A renewal changes none of these, so it writes no entry.
-- - `row_history_credential_sig`: the kept versions of the credential records by their signature, which tells of the
--   version a device measured whether it is one of the stored record. One entry per kept version.
--
-- `CREATE INDEX CONCURRENTLY` holds no writer up and cannot run in a transaction block: `agent-hub migrate` runs this
-- file after the transaction of the other pending files, one statement at a time (`agent_hub.db.migrate`). An
-- interrupted run leaves the version unrecorded; the next run drops what it left and builds again. An index holds no
-- data of its own: dropping one removes no row (KONZEPT E-66). The previous hub code runs on this schema unchanged.

DROP INDEX CONCURRENTLY IF EXISTS hub.row_history_credential_former;
CREATE INDEX CONCURRENTLY row_history_credential_former ON hub.row_history (sel_id, (row_key ->> 'id'))
  WHERE table_name = 'credential' AND (op = 'delete' OR old_values ->> 'owner_id' IS NOT NULL
    OR old_values ->> 'is_primary' = 'true');

DROP INDEX CONCURRENTLY IF EXISTS hub.row_history_credential_sig;
CREATE INDEX CONCURRENTLY row_history_credential_sig ON hub.row_history ((old_values ->> 'sig'))
  WHERE table_name = 'credential' AND old_values ->> 'sig' IS NOT NULL;
