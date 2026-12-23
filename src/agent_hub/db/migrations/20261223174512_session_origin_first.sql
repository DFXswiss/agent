-- 20261223174512_session_origin_first: the child lookup of a repeated registration reads only first children (ADR-1191, DFXswiss/intern#787)
-- requires: 20261223114939_session_origin_operation
-- transaction: none
--
-- `agent_hub.operations.children.child_of` answers the first child of an accepted `subagent.request`: `SELECT id FROM
-- hub.session WHERE origin_operation_id = %s AND retry_of IS NULL`. The index `session_origin_operation` of
-- `20261223114939_session_origin_operation` holds every session with an `origin_operation_id`, also each next attempt
-- of a refused child (`agent_hub.sessions.child_retry.start` copies the operation and sets `retry_of`), so its header's
-- "at most one entry" held only for operations without a retry; the result was right because the filter drops the
-- attempts. This partial index holds the first child alone (`agent_hub.operations.children.create_child` writes one
-- per accepted operation), so the lookup reads at most one entry; then the old index goes.
--
-- The new index is built before the old one is dropped, so the lookup always has one. `hub.session` grows with the
-- platform's history, so the build reads every row. `CREATE INDEX CONCURRENTLY` and `DROP INDEX CONCURRENTLY` do not
-- block the writers of the table and cannot run in a transaction block: `agent-hub migrate` runs this file after the
-- transaction of the other pending files, one statement at a time (`agent_hub.db.migrate`). An interrupted build leaves
-- an invalid index and the version unrecorded; the next run drops it and builds it again. An index holds no data of
-- its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_origin_first;
CREATE INDEX CONCURRENTLY session_origin_first ON hub.session (origin_operation_id)
  WHERE origin_operation_id IS NOT NULL AND retry_of IS NULL;
DROP INDEX CONCURRENTLY IF EXISTS hub.session_origin_operation;
