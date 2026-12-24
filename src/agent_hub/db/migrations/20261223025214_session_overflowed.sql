-- 20261223025214_session_overflowed: A partial index of the sessions that failed for an overflowed context, by task, so the device state reads them without the tasks' other sessions (V1, ADR-1191)
-- transaction: none
--
-- `GET /v1/device/state` names per main session the sessions of its task that failed `context_overflow`
-- (`overflowed_sessions`, `agent_hub.contexts.start_failures.OVERFLOWED_OF_SQL`). Through `session_task`, which holds
-- every session of a task, its subagents included, that read visited every session of each of the device's tasks to
-- test its state: for a device with 665 tasks it read 333 to 336 pages of `hub.session` when they were not cached,
-- 13.6 to 14.4 ms of the 16.4 to 17.3 ms of the statement and the largest part of the first request (104 to 112 ms on a
-- work VM with 1 core, violation V1 of docs/platform/hub-call-inventory/V1.md). This index holds only those sessions,
-- by task and newest first: the read takes them from the index alone and touches no other session. Such sessions are
-- rare, so the index is small.
--
-- Every column the index names is named by an index of `hub.session` already (`session_task`,
-- `session_capacity_refused`), so no update of a session that stayed on its page before (a heap-only update) has to
-- write its indexes now.
--
-- `hub.session` grows with the platform's history, so the build reads every row. `CREATE INDEX CONCURRENTLY` does not
-- block the writers of the table and cannot run in a transaction block: `agent-hub migrate` runs this file after the
-- transaction of the other pending files, one statement at a time (`agent_hub.db.migrate`). An interrupted build leaves
-- an invalid index and the version unrecorded; the next run drops the index and builds it again. An index holds no data
-- of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_overflowed;
CREATE INDEX CONCURRENTLY session_overflowed ON hub.session (task_id, created_at DESC, id DESC)
  WHERE state = 'failed' AND state_reason = 'context_overflow';
