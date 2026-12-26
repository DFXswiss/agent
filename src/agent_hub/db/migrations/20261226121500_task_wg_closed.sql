-- 20261226121500_task_wg_closed: the closed tasks of a workgroup by their close (ADR-1191, #2892)
-- transaction: none
--
-- The start tree of an organization (`agent_hub.sessions.starts`, the route `session-starts`) lists the tasks
-- closed within a day beside the open ones, workgroup by workgroup: `... WHERE t.wg_id = ... AND t.closed_at >= ...`. No
-- index names `closed_at`, so the read and its count examined every task the workgroup ever closed. This partial index
-- holds only closed tasks, by workgroup and time of the close, so those reads examine the tasks of that day and none of a
-- workgroup the caller does not read. A task enters it when it is closed and leaves it when it is opened again; no other
-- write of an open task touches it.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.task` and cannot run in a transaction block: it scans the
-- table twice (the build, then the validation of the rows written meanwhile) and waits before each phase, and before it
-- ends, for the transactions that could still use an older view of the table, so a long transaction delays it. `agent-hub
-- migrate` runs this file after the transaction of the other pending files, one statement at a time, and a rerun after an
-- interruption runs every statement again, so the drop at the start removes only an invalid or complete
-- `task_wg_closed`. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.task_wg_closed;
CREATE INDEX CONCURRENTLY task_wg_closed ON hub.task (wg_id, closed_at) WHERE closed_at IS NOT NULL;
