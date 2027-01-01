-- 20270101131500_pr_link_task_kept: Partial index that keeps the question for a task's link that is not closed off the scan of hub.pr_link (ADR-1191)
-- transaction: none
-- requires: 20261222232441_attention_inputs_open
--
-- The attention inputs ask what a close of an idle task may lose (`agent_hub.tasks.pending.unsaved_sql`, ADR-4681): for
-- a task whose device reported a missing draft, whether it has a link that is not closed, one row in the order of its
-- creation. No index held these rows in that order, so where a few tasks hold most links the planner expected to read
-- and sort nearly the whole table and chose a scan of it, as it did for the open links before
-- `20261222232441_attention_inputs_open`. This index holds exactly these rows, by task and in that order, so the planner
-- reads at most one entry.
--
-- The table grows with the platform's history, so the build reads every row. `CREATE INDEX CONCURRENTLY` does not block
-- the writers of the table and cannot run in a transaction block: `agent-hub migrate` runs this file after the
-- transaction of the other pending files, one statement at a time (`agent_hub.db.migrate`). An interrupted build leaves
-- an invalid index and the version unrecorded; the next run drops the index and builds it again. An index holds no data
-- of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.pr_link_task_kept;
CREATE INDEX CONCURRENTLY pr_link_task_kept ON hub.pr_link (task_id, created_at)
  WHERE outcome IS DISTINCT FROM 'closed';
