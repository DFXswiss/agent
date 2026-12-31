-- 20261231131418_task_active: the tasks that work or go on by themselves, for the passes and the operations' job (ADR-4759)
-- requires: 20261231131318_task_waits
-- transaction: none
--
-- The partial index holds the tasks of `agent_hub.sessions.derive.ACTIVE_TASK_SQL`: those that work, start, wait for
-- something that ends by itself or whose device does not answer. The passes of the hosted orchestrators start from them
-- (`agent_hub.orchestration.events.among_working`), and the job of the operations compares their stored states
-- (`agent_hub.operations.jobs`). It replaces `task_working`, which held only the first three states; a hub of the
-- version before reads its tasks by the other indexes of the table until it ends.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.task` and cannot run in a transaction block: see
-- `20261226121500_task_wg_closed` for its two scans, its waits and a rerun after an interruption. The drop at the
-- start removes only an invalid or complete `task_active`; an index holds no data of its own (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.task_active;
CREATE INDEX CONCURRENTLY task_active ON hub.task (id)
  WHERE state IN ('scheduling', 'starting', 'working', 'pending', 'unknown');
DROP INDEX CONCURRENTLY IF EXISTS hub.task_working;
