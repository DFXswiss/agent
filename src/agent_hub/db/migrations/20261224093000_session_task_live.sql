-- 20261224093000_session_task_live: the sessions of a task that have not ended, by task (ADR-1191, #2046)
-- transaction: none
--
-- The batched read of the needs of the tasks a move books (`agent_hub.capacity.room.need_many`, on the placement of a
-- child, a placed run and a placed work VM) reads the sessions of those tasks that have not ended: their work VMs
-- (`room.NEED_VMS`: `... WHERE s.task_id = ANY(...) AND s.state NOT IN ('stopped', 'failed')`) and their next
-- sessions a move created that have no VM yet (`room.NEED_BOOKED`). The index `session_task` holds every session a task
-- ever had, so such a read examined the whole history of the task. This partial index holds only the sessions that
-- have not ended, by task, so the rows those reads examine do not grow with the sessions a task ended. A session leaves
-- it when it ends.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.session` and cannot run in a transaction block: it
-- scans the table twice (the build, then the validation of the rows written meanwhile) and waits before each phase,
-- and before it ends, for the transactions that could still use an older view of the table, so a long transaction
-- delays it. `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a
-- time, and a rerun after an interruption runs every statement again, so the drop at the start removes only an invalid
-- or complete `session_task_live`. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_task_live;
CREATE INDEX CONCURRENTLY session_task_live ON hub.session (task_id) WHERE state NOT IN ('stopped', 'failed');
