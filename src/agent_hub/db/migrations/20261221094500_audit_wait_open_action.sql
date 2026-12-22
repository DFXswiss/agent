-- 20261221094500_audit_wait_open_action: the index of the waiting audit rows by action and organization, for the ordering of the saves of the pull overview (ADR-1191 V51)
-- requires: 20261221090500_audit_wait_writes
-- transaction: none
--
-- A save of `PUT /v1/orgs/{org}/pull-overview` stores its audit row to wait, never appends it at once, while an
-- earlier row of its organization still waits (`agent_hub.audit.readwait._EARLIER`), so the rows of one organization
-- reach the chain in the order of their saves. `audit_read_wait_open_action` holds the waiting rows only, by action
-- and organization, so that question reads no other waiting row however many wait.
--
-- `hub.audit_read_wait` is never pruned (E-66), so the build reads every row of it. `CREATE INDEX CONCURRENTLY` does
-- not block the writers of the table (the reads that store their row to wait, the sweeper's passes,
-- `reads_waiting`) and cannot run in a transaction block: `agent-hub migrate` runs this file after the transaction of
-- the other pending files, one statement at a time (`agent_hub.db.migrate`). An interrupted build leaves an invalid
-- index and the version unrecorded; the next run drops the index and builds it again. An index holds no data of its
-- own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_read_wait_open_action;
CREATE INDEX CONCURRENTLY audit_read_wait_open_action ON hub.audit_read_wait (action, org_id)
  WHERE chained_seq IS NULL;
