-- 20261226103700_milestone_list_indexes: The indexes the milestone list reads by under its filters, built concurrently (ADR-1191)
-- requires: 20261212151830_milestones
-- transaction: none
--
-- `milestone_ended_wg` gives the reached and cancelled milestones of one workgroup in the order of the list, for the
-- filter `wg`; `milestone_pr_task` finds the milestones a task's pull requests belong to, for the filter `task`
-- (`agent_hub.milestones.service.list_milestones`).
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of a table while it reads it and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.milestone_ended_wg;
CREATE INDEX CONCURRENTLY milestone_ended_wg ON hub.milestone (wg_id, updated_at DESC, id DESC)
  WHERE reached_at IS NOT NULL OR cancelled_at IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.milestone_pr_task;
CREATE INDEX CONCURRENTLY milestone_pr_task ON hub.milestone_pr (task_id) WHERE ended_at IS NULL;
