-- 20261223212858_session_waiting_first: the sweep reads the first children left waiting without a device from an index of them alone (ADR-1191, #2046)
-- requires: 20261215151500_session_retry_of
-- transaction: none
--
-- While the hub switch `child_anywhere` is off, a first child that waits without a device since its registration is
-- one left from a time the switch was on (rule E-92). The read of the waiting sessions leaves such children out in its
-- SQL (`agent_hub.scheduler.reschedule.FIRSTS_OUT`), and only the background sweep reads them, at most a batch per
-- pass, oldest first (`agent_hub.sessions.child_retry.LEFTOVER_SQL`: `... WHERE s.device_id IS NULL AND s.state =
-- 'requested' AND s.parent_session_id IS NOT NULL AND s.retry_of IS NULL ... ORDER BY s.created_at, s.id LIMIT n`).
-- This partial index holds exactly those children in that order, so the statement stops after the batch and reads no
-- other session; a child leaves it once it gets a device or ends.
--
-- `hub.session` grows with the platform's history, so the build reads every row. `CREATE INDEX CONCURRENTLY` does not
-- block the writers of the table and cannot run in a transaction block: `agent-hub migrate` runs this file after the
-- transaction of the other pending files, one statement at a time, and a rerun after an interruption runs every
-- statement again, so the drop at the start removes only an invalid or complete `session_waiting_first`. An index
-- holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_waiting_first;
CREATE INDEX CONCURRENTLY session_waiting_first ON hub.session (created_at, id)
  WHERE device_id IS NULL AND state = 'requested' AND parent_session_id IS NOT NULL AND retry_of IS NULL;
