-- 20261224160513_task_model_access_failed: A partial index of an owner's tasks that failed for want of model access, oldest failure first, so a credential write reads a bounded number of them (ADR-2431)
-- transaction: none
--
-- A write of a model credential continues the owner's tasks that failed `model_access_unavailable`
-- (`agent_hub.sessions.model_retry`, ADR-079 section 4): it reads at most six of them, oldest failure first, and leaves
-- the others to the scheduler's worker and its mark (`hub.model_retry_due`, ADR-2431). `hub.task` had no index of its
-- state, so that read went through every task of the owner (`task_owner`) and could not stop before it had found and
-- ordered all failed ones. This index holds only the tasks in that state, by owner and the time they entered it: the
-- read (`model_retry.FAILED_SQL`, and the worker's `DUE_SQL`, which name the state and the reason as constants) takes
-- them in order from the index and stops at its limit, so its cost does not grow with the owner's other tasks. A task
-- leaves the index when its attempt is created (its state changes).
--
-- A change of `state` already writes the task's indexes (`task_open_owner` names it, and the mark `count_xid` that
-- `task_count_xid` holds changes with it). A write of the task state that changes only `state_reason` and `state_at`
-- (a waiting task's new scheduler reason) could be a heap-only update before and now writes the task's indexes; such a
-- write also touches `last_activity_at`, which `task_open_owner` names, in the same transaction.
--
-- `hub.task` grows with the platform's history, so the build reads every row. `CREATE INDEX CONCURRENTLY` does not block
-- the writers of the table and cannot run in a transaction block: `agent-hub migrate` runs this file after the
-- transaction of the other pending files, one statement at a time (`agent_hub.db.migrate`). An interrupted build leaves
-- an invalid index and the version unrecorded; the next run drops the index and builds it again. An index holds no data
-- of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.task_model_access_failed;
CREATE INDEX CONCURRENTLY task_model_access_failed ON hub.task (owner_id, state_at, id)
  WHERE state = 'failed' AND state_reason = 'model_access_unavailable';
