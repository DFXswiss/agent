-- 20261229003401_access_limit_record: the limits of an own subscription by its record
-- requires: 20261229003400_access_limit_by_record
-- transaction: none
--
-- - `access_limit_record_open`: the limits of a record that can still hold (`agent_hub.models.limits.active`);
-- - `access_limit_record_at`: every limit of a record, newest first (`agent_hub.subscriptions.refusals`).
--
-- Both hold only the limits kept under an owner's key. `CREATE INDEX CONCURRENTLY` holds no writer up and cannot run in
-- a transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one
-- statement at a time (`agent_hub.db.migrate`). An interrupted run leaves the version unrecorded; the next run drops
-- what it left and builds again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66). The
-- previous hub code runs on this schema unchanged.

DROP INDEX CONCURRENTLY IF EXISTS hub.access_limit_record_open;
CREATE INDEX CONCURRENTLY access_limit_record_open ON hub.access_limit (credential_id)
  WHERE credential_id IS NOT NULL AND ended_at IS NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.access_limit_record_at;
CREATE INDEX CONCURRENTLY access_limit_record_at ON hub.access_limit (credential_id, at, id)
  WHERE credential_id IS NOT NULL;
