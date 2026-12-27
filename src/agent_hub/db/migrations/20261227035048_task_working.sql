-- 20261227035048_task_working: the tasks that work or are about to, for the passes of the hosted orchestrators (#2996)
-- transaction: none
--
-- A user's passes come sooner while one of the user's watched tasks works (`agent_hub.orchestration.events.working`).
-- The job looks at 50 users per statement; without an index on the tasks that work it read every watched task of them:
-- 10,000 rows for 200 each, 66 ms with all of them in memory and up to 146 ms. This partial index holds only the tasks
-- that work or are about to, as many as the devices run at once, and the look starts from them.
--
-- Every change of `state` into or out of these states writes the index. `state` is part of the predicates of
-- `task_open_owner` and `task_wg_open` already, so no update of `state` could stay within its page before either.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.task` and cannot run in a transaction block: see
-- `20261226121500_task_wg_closed` for its two scans, its waits and a rerun after an interruption. The drop at the
-- start removes only an invalid or complete `task_working`; an index holds no data of its own (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.task_working;
CREATE INDEX CONCURRENTLY task_working ON hub.task (id) WHERE state IN ('scheduling', 'starting', 'working');
