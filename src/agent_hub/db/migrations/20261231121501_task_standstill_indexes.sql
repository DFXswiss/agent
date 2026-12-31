-- 20261231121501_task_standstill_indexes: Partial indexes of the ended links of a task and of the open attention records (ADR-4783, ADR-1191)
-- transaction: none
-- requires: 20261231121500_task_standstill
--
-- - `pr_link_task_ended`: the read of a task's attention inputs asks of an idle task when its newest pull request ended
--   (`agent_hub.tasks.completion.closes_sql`). The task is a parameter of a correlated subquery, so without an index in
--   that order the planner may scan every link where a few tasks hold most of them, as
--   `20261222232441_attention_inputs_open` found for the open ones;
-- - `task_attention_open`: the jobs `attention.standstill` and `attention.recheck` look at the open records every
--   minute. Most records are of closed tasks and stay for ever.
--
-- Both tables grow with the platform's history, so the builds read every row. `CREATE INDEX CONCURRENTLY` does not block
-- the writers of the tables and cannot run in a transaction block: `agent-hub migrate` runs this file after the
-- transaction of the other pending files, one statement at a time (`agent_hub.db.migrate`). An interrupted build leaves
-- an invalid index and the version unrecorded; the next run drops the index and builds it again. An index holds no data
-- of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.pr_link_task_ended;
CREATE INDEX CONCURRENTLY pr_link_task_ended ON hub.pr_link (task_id, outcome_seen_at)
  WHERE session_id IS NOT NULL AND outcome IS NOT NULL;
DROP INDEX CONCURRENTLY IF EXISTS hub.task_attention_open;
CREATE INDEX CONCURRENTLY task_attention_open ON hub.task_attention (task_id) WHERE reason <> 'closed';
