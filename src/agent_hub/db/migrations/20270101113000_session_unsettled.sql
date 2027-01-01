-- 20270101113000_session_unsettled: the live sessions that may be more than at rest, by task (ADR-4759)
-- transaction: none
-- requires: 20261231161500_session_meaning
--
-- The job of the operations compares the stored state of a task with its parts every 30 seconds
-- (`agent_hub.operations.jobs.ACTIVE_SQL`). It found a task by its own state, by a running operation or by a stop of
-- the model provider, so a resting task whose subagent waits for its model quota was not compared before its next write,
-- and neither was one of which the meaning of a session could not be written because another transaction held that
-- session. This partial index names both: a live session that starts, works or waits by its own columns, or whose
-- stored meaning says so (`agent_hub.sessions.work.UNSETTLED_SQL`). A session leaves it when it rests and its stored
-- meaning says the same, and when it ends, so the index stays small whatever the platform's history.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.session` and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again (KONZEPT E-66: dropping an index removes no row).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_unsettled;
CREATE INDEX CONCURRENTLY session_unsettled ON hub.session (task_id)
  WHERE state NOT IN ('stopped', 'failed') AND state <> 'stopping' AND ((state NOT IN ('idle', 'suspended') OR wait_until IS NOT NULL OR github_wait_until IS NOT NULL OR retry_wait_until IS NOT NULL OR state_reason = 'model_quota_exhausted' OR (interrupted_at IS NOT NULL AND (interruption_ended_at IS NULL OR interruption_ended_at < interrupted_at))) OR meaning ->> 'kind' = 'work' OR meaning ->> 'kind' = 'wait' OR meaning ->> 'kind' = 'unknown');
