-- 20261224193351_operation_unstarted_index: The search of the expiry job for overdue operations, by a partial index (ADR-1191)
-- transaction: none
--
-- The job `operations.expire` searches every 30 s for the operations that are `received` or `accepted` for too long
-- (`agent_hub.operations.jobs.DUE_SQL`). No index led to them, so the search read the whole table, which grows with
-- the platform's history. An operation is in one of the two states only until its decision and its start, and the job
-- ends it at its limit, so `operation_unstarted` holds the few that wait now, in the order the search returns them.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.operation while it reads it and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement
-- at a time (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next
-- run drops the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT
-- E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.operation_unstarted;
CREATE INDEX CONCURRENTLY operation_unstarted ON hub.operation (created_at, id)
  WHERE state IN ('received', 'accepted');
