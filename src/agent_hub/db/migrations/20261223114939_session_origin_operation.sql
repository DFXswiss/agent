-- 20261223114939_session_origin_operation: a partial index that keeps the child lookup of a repeated registration off a table scan (ADR-1191, DFXswiss/intern#787)
-- transaction: none
--
-- A repeated registration of an operation answers its original decision (`agent_hub.operations.register._replay`),
-- and for an accepted `subagent.request` it names the child the registration created
-- (`agent_hub.operations.children.child_of`: `SELECT id FROM hub.session WHERE origin_operation_id = %s AND retry_of
-- IS NULL`, the first child, never a next attempt of `agent_hub.sessions.child_retry`). No index held that column, so
-- every such repetition read every row of `hub.session`: 119.7 ms beside 300 000 sessions in the ADR-1191 measurement
-- of DFXswiss/agent#2220 (priority 1 of ADR-1191). This partial index holds only the first child of each operation:
-- `agent_hub.operations.children.create_child` writes one per accepted operation, and every next attempt
-- (`agent_hub.sessions.child_retry.start`, which copies `origin_operation_id` and sets `retry_of`) stays out of it, so
-- the lookup reads at most one entry; a refused registration no longer asks at all.
--
-- `hub.session` grows with the platform's history, so the build reads every row. `CREATE INDEX CONCURRENTLY` does not
-- block the writers of the table and cannot run in a transaction block: `agent-hub migrate` runs this file after the
-- transaction of the other pending files, one statement at a time (`agent_hub.db.migrate`). An interrupted build leaves
-- an invalid index and the version unrecorded; the next run drops the index and builds it again. An index holds no data
-- of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_origin_operation;
CREATE INDEX CONCURRENTLY session_origin_operation ON hub.session (origin_operation_id)
  WHERE origin_operation_id IS NOT NULL AND retry_of IS NULL;
