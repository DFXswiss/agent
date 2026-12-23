-- 20261223025214_session_overflowed: Two partial indexes by task, so the device state reads a task's overflowed and main sessions without its other sessions (V1, ADR-1191)
-- transaction: none
--
-- `GET /v1/device/state` asks two things of the history of each of the device's tasks, through `session_task`, which
-- holds every session of the task, its subagents included, so each read visited the rows of sessions it then dropped:
--
-- - `overflowed_sessions` (`agent_hub.contexts.start_failures.OVERFLOWED_OF_SQL`): the sessions that failed
--   `context_overflow`. The read visited every session of each task to test its state: for a device with 665 tasks it
--   read 334 pages of `hub.session` when they were not cached, 13.6 ms of the 16.4 ms of the statement and the largest
--   part of the first request (104 to 112 ms on a work VM with 1 core, violation V1 of
--   docs/platform/hub-call-inventory/V1.md). `session_overflowed` holds only those sessions, by task and newest first:
--   the read takes them from the index alone. Such sessions are rare, so the index is small.
-- - `resume_from` and the previous start of the checkpoint offer (`agent_hub.sessions.device_state.RESUME_FROM_SQL`,
--   `agent_hub.contexts.start_failures._PREVIOUS_MANY`): the newest main session before a given one. The read walked
--   back over every session in between, each subagent of the previous main session included. `session_main_task`
--   holds only the main sessions (`depth = 0`), in the order of `session_task`, so the walk meets no subagent.
--
-- Every column the two indexes name is named by an index of `hub.session` already (`session_task`,
-- `session_capacity_refused`, `session_device_live`), so no update of a session that stayed on its page before
-- (a heap-only update) has to write its indexes now.
--
-- `hub.session` grows with the platform's history, so the builds read every row. `CREATE INDEX CONCURRENTLY` does not
-- block the writers of the table and cannot run in a transaction block: `agent-hub migrate` runs this file after the
-- transaction of the other pending files, one statement at a time (`agent_hub.db.migrate`). An interrupted build leaves
-- an invalid index and the version unrecorded; the next run drops the index and builds it again. An index holds no data
-- of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_overflowed;
CREATE INDEX CONCURRENTLY session_overflowed ON hub.session (task_id, created_at DESC, id DESC)
  WHERE state = 'failed' AND state_reason = 'context_overflow';
DROP INDEX CONCURRENTLY IF EXISTS hub.session_main_task;
CREATE INDEX CONCURRENTLY session_main_task ON hub.session (task_id, created_at, id) WHERE depth = 0;
