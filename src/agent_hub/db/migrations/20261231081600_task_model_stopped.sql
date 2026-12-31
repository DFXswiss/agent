-- 20261231081600_task_model_stopped: A partial index of the idle tasks the model provider stopped (ADR-4686)
-- transaction: none
--
-- The hub looks every 15 seconds for the tasks that stand still after a refusal of the model provider
-- (`agent_hub.sessions.model_wake.STOPPED_SQL`). A task carries such a reason only while the stop holds it, so the index
-- stays small whatever the platform's history. A stop for want of credit is not in it: only a person ends that one.
--
-- `hub.task` grows with the platform's history, so the build reads every row. `CREATE INDEX CONCURRENTLY` does not block
-- the writers of the table and cannot run in a transaction block: `agent-hub migrate` runs this file after the
-- transaction of the other pending files, one statement at a time (`agent_hub.db.migrate`). An interrupted build leaves
-- an invalid index and the version unrecorded; the next run drops the index and builds it again (KONZEPT E-66: dropping
-- an index removes no row).

DROP INDEX CONCURRENTLY IF EXISTS hub.task_model_stopped;
CREATE INDEX CONCURRENTLY task_model_stopped ON hub.task (id)
  WHERE state = 'idle' AND state_reason IN ('model_rate_limit', 'model_overloaded', 'model_server_error', 'model_authentication_failed');
