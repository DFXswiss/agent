-- 20270101185600_ci_placement_waiting: index of the waiting checks of a task in the order of the queue
-- transaction: none
-- requires: 20270101185500_ci_placement_task
--
-- A page of the checks of a task that wait for a device (`agent_hub.cicontrol.waits`) begins at its place in this index
-- and reads the rows of the page alone, however many checks of the task wait.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.ci_placement and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).
--
-- The previous hub code runs on this schema unchanged: it never names the index and reads by `ci_head_open_task`.

DROP INDEX CONCURRENTLY IF EXISTS hub.ci_placement_waiting;
CREATE INDEX CONCURRENTLY ci_placement_waiting ON hub.ci_placement (task_id, priority, created_at, id)
  WHERE state = 'requested' AND task_id IS NOT NULL;
