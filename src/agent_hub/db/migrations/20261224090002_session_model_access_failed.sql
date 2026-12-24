-- 20261224090002_session_model_access_failed: A partial index of the main sessions that failed for want of model access, by task, so the scheduler's sweep finds the attempts a credential write left without reading every task (ADR-2431)
-- transaction: none
--
-- A credential write creates at most five attempts of the owner's tasks that failed `model_access_unavailable` and
-- leaves the others to the scheduler's worker, which holds them only in memory (ADR-2431). The job
-- `scheduler.reschedule` creates every attempt no path created (`agent_hub.sessions.model_retry.catch_up`): a task
-- whose newest main session failed for that reason before its owner stored a model credential. `hub.task` has no index
-- of its state and `hub.session` none of its reason, so that read went through every task or every session. This index
-- holds only those sessions, by task: the read takes them from the index in the order of the task IDs and probes the
-- newer main session (`session_task`) and the credential (`credential_owner_kinds`) of each. Such sessions are rare
-- (one per such failure), so the index is small.
--
-- Every column the index names is named by an index of `hub.session` already (`session_task`, `session_overflowed`),
-- and `depth` never changes, so no update of a session that stayed on its page before (a heap-only update) has to
-- write its indexes now.
--
-- `hub.session` grows with the platform's history, so the build reads every row. `CREATE INDEX CONCURRENTLY` does not
-- block the writers of the table and cannot run in a transaction block: `agent-hub migrate` runs this file after the
-- transaction of the other pending files, one statement at a time (`agent_hub.db.migrate`). An interrupted build leaves
-- an invalid index and the version unrecorded; the next run drops the index and builds it again. An index holds no data
-- of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_model_access_failed;
CREATE INDEX CONCURRENTLY session_model_access_failed ON hub.session (task_id, created_at DESC, id DESC)
  WHERE depth = 0 AND state = 'failed' AND state_reason = 'model_access_unavailable';
