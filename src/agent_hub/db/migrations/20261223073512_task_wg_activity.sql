-- 20261223073512_task_wg_activity: the index of the plain task list of a workgroup by its latest activity, built concurrently
-- transaction: none
--
-- The plain task list of a workgroup (`GET /v1/workgroups/{wg}/tasks`, `order=activity`, the order the task overview
-- asks for, `agent_hub.tasks.read.list_tasks`) reads `WHERE t.wg_id = $1 ORDER BY t.last_activity_at DESC, t.id DESC
-- LIMIT 51`, its next page the same below the cursor `(t.last_activity_at, t.id) < ($2, $3)`. No index of hub.task
-- has that key: `task_wg` orders by the creation, and `task_wg_status`, `task_wg_assignee` and `task_wg_topic` order by
-- the latest activity only below a status, an assignee or a topic. So every page read every task of the workgroup and
-- sorted it: at 100,000 tasks its plan took 30 ms, the request 28.7 ms median and 75.3 ms at most, growing with
-- the workgroup (2026-12-23, hub-call inventory V16). With this index a page is the first 51 entries of one range of
-- it, 4.5 ms median at 100,000 tasks.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.task while it reads the table and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement
-- at a time (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next
-- run drops the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT
-- E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.task_wg_activity;
CREATE INDEX CONCURRENTLY task_wg_activity ON hub.task (wg_id, last_activity_at DESC, id DESC);
