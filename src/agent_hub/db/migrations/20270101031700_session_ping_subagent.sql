-- 20270101031700_session_ping_subagent: the pings of a subagent's end, by the subagent (ADR-4685, ADR-1191)
-- transaction: none
-- requires: 20261231071100_step_wake_indexes
--
-- The job `notifications.wake_steps` asks for each missed end of a subagent's turn whether a ping of it was written
-- already, delivered or not (`agent_hub.notifications.steps`). The other indexes by session or reference hold only the
-- undelivered pings, so that question read every ping of the hub. The index holds the pings of subagents alone.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block.
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time, and a
-- rerun after an interruption runs every statement again, so the drop in front of the index removes only an invalid or
-- complete index of this file, never a row (KONZEPT E-66). Additive: the previous hub code neither reads nor needs it.

DROP INDEX CONCURRENTLY IF EXISTS hub.session_ping_subagent;
CREATE INDEX CONCURRENTLY session_ping_subagent ON hub.session_ping (ref, created_at)
  WHERE kind = 'subagent.finished';
