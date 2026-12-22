-- 20261219184500_audit_task_rare: the index of a task's rare audit actions, a model switch and a closing
-- transaction: none
--
-- Two reads look for a rare action among the audit rows of one task: `GET /v1/tasks/{task}` the task's newest model
-- switch (`agent_hub.tasks.read.model_switch`, `session.model_switched`) and the restart check of the pr-watch
-- (`agent_hub.contexts.watch._may_restart`) a `task.close` after the session started. No index fitted them:
-- `audit_task_action` holds other actions only, so both walked `audit_task` (task, seq) and filtered the action row by
-- row, all of a long task's history when the action is missing (production 2026-12-19: statement 283a68a9c3df 89 times
-- over 100 ms, at most 1,961.9 ms; 6bb084a05aac 37 times, at most 989.6 ms). `audit_task_rare` holds exactly the rows
-- of the two actions, by task, action and newest first, with the time the restart check compares, so either read takes
-- the rows of its action and task alone. The reads name the action as a literal, so a generic plan of the prepared
-- statement matches the predicate as well.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_task_rare;
CREATE INDEX CONCURRENTLY audit_task_rare ON hub.audit (task_id, action, seq DESC) INCLUDE (at)
  WHERE action IN ('session.model_switched', 'task.close');
