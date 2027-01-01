-- 20261231080001_audit_task_driver: the coordinator's rows and the waits for GitHub's budget of a task by time (ADR-1191)
-- transaction: none
--
-- The figures of the pull request process (`agent_hub.coordinator.figurestore`) read a task's audit rows
-- `task.mode_driver` and `github.quota_wait` of a period. The partial indexes by task and action (`audit_task_action`,
-- `audit_task_rare`) hold other actions, and `audit_task` and `audit_org_task` walk every row of the task: a long task
-- has hundreds of thousands. This index holds these two actions alone, so a period is one range of it.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.audit while it reads it and cannot run in a transaction
-- block. `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time,
-- and a rerun after an interruption runs every statement again, so the drop at the start removes only an invalid or
-- complete `audit_task_driver`. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).
-- Additive: the previous hub code neither reads nor needs it.

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_task_driver;
CREATE INDEX CONCURRENTLY audit_task_driver ON hub.audit (task_id, action, at, seq)
  WHERE action IN ('task.mode_driver', 'github.quota_wait');
