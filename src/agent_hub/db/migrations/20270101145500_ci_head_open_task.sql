-- 20270101145500_ci_head_open_task: index of the open heads of a task, for its checks that wait for a device
-- transaction: none
-- requires: 20261230133000_hub_ci_controller
--
-- The list of the CI runs of a task names its checks that wait for a device (`agent_hub.cicontrol.waits`). The hub keeps
-- every head (KONZEPT E-66), and the heads had no index by their task, so the read went over the queue of the whole hub.
-- Through this partial index it begins with the open heads of the task and reads their checks alone.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.ci_head and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).
--
-- The previous hub code runs on this schema unchanged: it never names the index.

DROP INDEX CONCURRENTLY IF EXISTS hub.ci_head_open_task;
CREATE INDEX CONCURRENTLY ci_head_open_task ON hub.ci_head (task_id) WHERE state = 'open';
