-- 20261214164819_routing_indexes: partial indexes of the routing's reads of hub.audit and hub.session_transition, built concurrently
-- transaction: none
--
-- The routing of the prompts (`agent_hub.sessions.prompts.MAIN_SESSIONS_SQL`) and the checks around it read, per
-- session, a few audit rows of one action and the session's `working` transitions. Without these indexes each such
-- read walked every audit row of the session (`audit_session`: session_id, seq) or every transition of the session
-- from the table; with millions of audit rows one request of a device's state took seconds and eight of them held the
-- whole pool of the hub (2026-12-14). Each index holds only the rows its reads need, so a read is an index probe:
--
-- - `audit_session_action`: the audit rows by session of the actions the routing and its callers ask for -
--   `session.prompt_refused` (a refused prompt is a step, `MAIN_SESSIONS_SQL`), `session.control` (a person stopped
--   or interrupted the session: `prompts.STOPPED_BY_PERSON_SQL`, `failover.HELD_SQL`, `marks.PERSON_STOP_SQL`),
--   `task.moved` (`prompts.MOVED_ROW_SQL`) and `task.queue_wait` (`marks.QUEUE_MARK_SQL`, `marks.QUEUE_FLAG_SQL`,
--   `stuck.FLAGGED_HELD_SQL`, `stuck.BUSY_CUT_SQL`).
-- - `audit_pr_outcome`: the outcomes of a task's pull request links (`agent_hub.tasks.completion`, `_WATCHED`).
-- - `audit_task_action`: the audit rows by task of `task.placement` (the newest names who chose the task's device:
--   `agent_hub.scheduler.load.TASK_PIN_SQL`, read for the device state and every placement of a next session) and of
--   `task.queue_wait` (`agent_hub.capacity.stuck.RECORDED_SQL`, once per task and outcome).
-- - `session_transition_working`: a session's `working` transitions with their time and reason, the steps of
--   `MAIN_SESSIONS_SQL` (read from the index alone).
-- - `session_transition_first`: the reason of a session's first transition (read from the index alone).
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of a table while it reads it, and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). A build that was interrupted leaves an invalid index and the version unrecorded; the next
-- run drops each index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT
-- E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_session_action;
CREATE INDEX CONCURRENTLY audit_session_action ON hub.audit (session_id, action, at)
  WHERE action IN ('session.prompt_refused', 'session.control', 'task.moved', 'task.queue_wait');

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_pr_outcome;
CREATE INDEX CONCURRENTLY audit_pr_outcome ON hub.audit (task_id, target_id) WHERE action = 'pr.outcome';

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_task_action;
CREATE INDEX CONCURRENTLY audit_task_action ON hub.audit (task_id, action, seq)
  WHERE action IN ('task.placement', 'task.queue_wait');

DROP INDEX CONCURRENTLY IF EXISTS hub.session_transition_working;
CREATE INDEX CONCURRENTLY session_transition_working ON hub.session_transition (session_id, received_at)
  INCLUDE (reason) WHERE state = 'working';

DROP INDEX CONCURRENTLY IF EXISTS hub.session_transition_first;
CREATE INDEX CONCURRENTLY session_transition_first ON hub.session_transition (session_id) INCLUDE (reason)
  WHERE seq = 1;
