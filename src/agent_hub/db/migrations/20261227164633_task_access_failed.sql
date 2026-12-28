-- 20261227164633_task_access_failed: A partial index of an owner's tasks that failed for want of an access of either agent program, oldest failure first (ADR-2431)
-- transaction: none
--
-- A write of a model credential reads a bounded number of the owner's tasks that failed for want of an access, oldest
-- failure first (`agent_hub.sessions.model_retry.FAILED_SQL`, and the worker's `DUE_SQL`). A task without a pinned
-- combination fails `model_access_unavailable`, a task pinned to one of either agent program `combination_unavailable`
-- (ADR-1027). The index `task_model_access_failed` (`20261224160513_task_model_access_failed`) holds the first reason
-- only; this one holds both in one order, so the read takes them from the index and stops at its limit, whatever the
-- owner's other tasks. Which credential serves a task is no part of the index: the read returns it as a column.
--
-- `task_model_access_failed` stays: the previous hub code reads through it, also after a rollback. An index holds no
-- data of its own, and a task is in either index only while it is failed.
--
-- `hub.task` grows with the platform's history, so the build reads every row. `CREATE INDEX CONCURRENTLY` does not block
-- the writers of the table and cannot run in a transaction block: `agent-hub migrate` runs this file after the
-- transaction of the other pending files, one statement at a time (`agent_hub.db.migrate`). An interrupted build leaves
-- an invalid index and the version unrecorded; the next run drops the index and builds it again (KONZEPT E-66: dropping
-- an index removes no row).

DROP INDEX CONCURRENTLY IF EXISTS hub.task_access_failed;
CREATE INDEX CONCURRENTLY task_access_failed ON hub.task (owner_id, state_at, id)
  WHERE state = 'failed' AND state_reason IN ('model_access_unavailable', 'combination_unavailable');
