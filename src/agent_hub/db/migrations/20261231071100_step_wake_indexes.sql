-- 20261231071100_step_wake_indexes: the searches for a step whose end was lost, by partial indexes (ADR-4685, ADR-1191)
-- transaction: none
-- requires: 20261231071000_step_wake
--
-- - `session_ping_due`: the job `notifications.wake_steps` looks every 30 s for the pings whose delivery is due.
-- - `operation_executing`: the job `operations.expire` ends an operation that has been `executing` for longer than any
--   work of its type takes. The index holds the few that execute now, in the order the search returns them.
-- - `session_child_active`: the job `notifications.wake_steps` compares the turns of subagents that ended within the
--   last hour with the wakes of their parents. The index orders the children alone by their newest transition.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the tables and cannot run in a transaction block.
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time, and a
-- rerun after an interruption runs every statement again, so the drop in front of each index removes only an invalid or
-- complete index of this file, never a row (KONZEPT E-66). Additive: the previous hub code neither reads nor needs them.

DROP INDEX CONCURRENTLY IF EXISTS hub.session_ping_due;
CREATE INDEX CONCURRENTLY session_ping_due ON hub.session_ping (next_at, id)
  WHERE next_at IS NOT NULL;
DROP INDEX CONCURRENTLY IF EXISTS hub.operation_executing;
CREATE INDEX CONCURRENTLY operation_executing ON hub.operation (started_at, id)
  WHERE state = 'executing';
DROP INDEX CONCURRENTLY IF EXISTS hub.session_child_active;
CREATE INDEX CONCURRENTLY session_child_active ON hub.session (active_at, id)
  WHERE parent_session_id IS NOT NULL;
