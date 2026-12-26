-- 20261226102801_operation_filter_indexes: The operations of a workgroup by type and state, newest first, by two indexes (ADR-1191)
-- transaction: none
--
-- `GET /v1/device/workgroups/{{wg}}/operations` lists the operations of a workgroup newest first, filtered by type and
-- state (`agent_hub.analysis.reads.operations`, V54 of docs/platform/hub-call-inventory). The index `operation_wg` gives
-- the order but not the filter, so a rare type or state read the whole period to fill a page or to find nothing.
-- `operation_wg_type` serves a type with one state or with each of the nine states, `operation_wg_state` a state alone.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.operation while it reads it and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement
-- at a time (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next
-- run drops the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT
-- E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.operation_wg_type;
CREATE INDEX CONCURRENTLY operation_wg_type ON hub.operation (wg_id, type, state, created_at DESC, id DESC);
DROP INDEX CONCURRENTLY IF EXISTS hub.operation_wg_state;
CREATE INDEX CONCURRENTLY operation_wg_state ON hub.operation (wg_id, state, created_at DESC, id DESC);
