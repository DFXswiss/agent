-- 20261227094623_task_history_indexes: the history of a task, one page newest first (LISTS-HUB-PARTS)
-- transaction: none
--
-- The history of a task (`agent_hub.tasks.history`, `GET /v1/tasks/{task}/history`) joins the audit rows that change
-- the task with its sealed events `task.meta` and `task.fields` by time, and counts both. A task has many times more
-- other audit rows and events (every operation, every message), and no index orders these few by time: the read would
-- walk all of them. The two partial indexes hold exactly the entries of the list - their conditions are those of the
-- read, word for word -, in its order, so a page reads its entries alone and the total is counted from the index.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the tables while it reads them and cannot run in a
-- transaction block. `agent-hub migrate` runs this file after the transaction of the other pending files, one statement
-- at a time, and a rerun after an interruption runs every statement again, so the drops remove only an invalid or
-- complete index of this file. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_task_history;
CREATE INDEX CONCURRENTLY audit_task_history ON hub.audit (task_id, at DESC, seq DESC)
  WHERE action IN ('task.create', 'task.close', 'task.link', 'task.unlink')
    OR (action = 'task.fields' AND (detail -> 'status' IS NOT NULL OR detail -> 'status_id' IS NOT NULL
      OR detail -> 'urgency' IS NOT NULL OR detail -> 'assignee_id' IS NOT NULL OR detail -> 'topic_id' IS NOT NULL));
DROP INDEX CONCURRENTLY IF EXISTS hub.event_task_history;
CREATE INDEX CONCURRENTLY event_task_history ON hub.event (task_id, scope_id, received_at DESC, scope_seq DESC)
  WHERE kind IN ('task.meta', 'task.fields');
