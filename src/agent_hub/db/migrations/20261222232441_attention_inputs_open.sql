-- 20261222232441_attention_inputs_open: Partial indexes that keep the attention's per-task reads of open links and running operations off the table scans (ADR-1191)
-- transaction: none
--
-- The read of a task's attention inputs (`agent_hub.attention.store._INPUTS`) asks per task whether it has an open
-- link of a session (`hub.pr_link`) and a running operation (`hub.operation`). The task is a parameter of a correlated
-- subquery, so the planner estimates its rows from the column's distinct values, not from the task: where a few tasks
-- hold most links - an orchestrating task links hundreds - it expects the first match at once and scans the table, and
-- a task without a link reads every row (120.2 ms at 1,000,000 links on develop 57db10d, priority 1 of ADR-1191).
-- The read now asks for the oldest open link and the newest running operation of the task (`ORDER BY ... LIMIT 1`):
-- these two indexes hold exactly those rows in that order, by task, so the planner reads at most one entry, and a scan
-- of the table would have to sort every row it keeps, which no estimate makes cheaper.
--
-- Both tables grow with the platform's history, so the builds read every row. `CREATE INDEX CONCURRENTLY` does not block
-- the writers of the tables and cannot run in a transaction block: `agent-hub migrate` runs this file after the
-- transaction of the other pending files, one statement at a time (`agent_hub.db.migrate`). An interrupted build leaves
-- an invalid index and the version unrecorded; the next run drops the index and builds it again. An index holds no data
-- of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.pr_link_task_open;
CREATE INDEX CONCURRENTLY pr_link_task_open ON hub.pr_link (task_id, created_at)
  WHERE session_id IS NOT NULL AND outcome IS NULL;
DROP INDEX CONCURRENTLY IF EXISTS hub.operation_task_running;
CREATE INDEX CONCURRENTLY operation_task_running ON hub.operation (task_id, created_at DESC, id DESC)
  WHERE state IN ('accepted', 'executing');
