-- 20270101031600_session_main_rested: the resting main sessions by their newest transition (ADR-4685, ADR-1191)
-- transaction: none
-- requires: 20261231071100_step_wake_indexes
--
-- The job `notifications.wake_steps` looks every 30 s for a main session whose rest its device reported late and reads
-- the subagents of that session once more (`agent_hub.notifications.steps`). The index holds the resting main sessions
-- alone, in the order of their newest transition, so a pass reads only those that came to rest since the last one.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block.
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time, and a
-- rerun after an interruption runs every statement again, so the drop in front of the index removes only an invalid or
-- complete index of this file, never a row (KONZEPT E-66). Additive: the previous hub code neither reads nor needs it.

DROP INDEX CONCURRENTLY IF EXISTS hub.session_main_rested;
CREATE INDEX CONCURRENTLY session_main_rested ON hub.session (active_at, id)
  WHERE depth = 0 AND state IN ('idle', 'suspended');
