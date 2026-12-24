-- 20261223212858_session_waiting_first: the sweep reads the first children left waiting without a device from an index of them alone (ADR-1191, #2046)
-- requires: 20261215151500_session_retry_of
-- transaction: none
--
-- While the hub switch `child_anywhere` is off, a first child that waits without a device since its registration is
-- one left from a time the switch was on (rule E-92). The reads of the waiting sessions leave such children out in
-- their SQL (`agent_hub.scheduler.reschedule.FIRSTS_OUT`), and only the background job ends them, at most a batch per
-- pass from where its last pass stopped (`agent_hub.sessions.child_retry.LEFTOVER_SQL`: `... WHERE s.device_id IS NULL
-- AND s.state = 'requested' AND s.parent_session_id IS NOT NULL AND s.retry_of IS NULL AND (s.created_at, s.id) > (...)
-- ORDER BY s.created_at, s.id LIMIT n`). This partial index holds exactly those children in that order, and the
-- position is its own condition, so the statement reads at most the batch of entries and no other session, whatever
-- the number of children left in any workgroup; a child leaves it once it gets a device or ends.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.session` and cannot run in a transaction block: it
-- scans the table twice (the build, then the validation of the rows written meanwhile) and waits before each phase,
-- and before it ends, for the transactions that could still use an older view of the table, so a long transaction
-- delays it. `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a
-- time, and a rerun after an interruption runs every statement again, so the drop at the start removes only an invalid
-- or complete `session_waiting_first`. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_waiting_first;
CREATE INDEX CONCURRENTLY session_waiting_first ON hub.session (created_at, id)
  WHERE device_id IS NULL AND state = 'requested' AND parent_session_id IS NOT NULL AND retry_of IS NULL;
