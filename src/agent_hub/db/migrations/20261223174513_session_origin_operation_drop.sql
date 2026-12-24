-- 20261223174513_session_origin_operation_drop: the index of every session with an operation goes once the index of first children exists (ADR-1191, #2307)
-- requires: 20261223174512_session_origin_first
-- transaction: none
--
-- `20261223174512_session_origin_first` built `session_origin_first`, which serves the child lookup of a repeated
-- registration (`agent_hub.operations.children.child_of`). The index `session_origin_operation` of
-- `20261223114939_session_origin_operation` is then no longer read. It is dropped in a file of its own, after the
-- version of the new index is recorded, so the lookup always has an index: a rerun of this file after an interruption
-- finds the old index gone or still there, and `session_origin_first` is never touched here.
--
-- `DROP INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files (`agent_hub.db.migrate`). An
-- index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_origin_operation;
