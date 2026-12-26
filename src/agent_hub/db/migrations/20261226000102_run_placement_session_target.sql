-- 20261226000102_run_placement_session_target: The placed test runs of a session on a device, by one index entry (ML-18)
-- transaction: none
-- requires: 20261219103000_run_placement
--
-- The hub takes a sample of a work VM from a device its session does not run on only when it placed a test run or a
-- work VM of that session there (`agent_hub.outbox.handlers_metrics.PLACED_ON`, `PLACED_MANY`). `run_placement_session`
-- is over the session and the time, so a session with no run on the pushing device had its whole history read.
-- `run_placement_session_target` answers it by one entry per session, as `work_placement_session` does for work VMs.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.run_placement and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.run_placement_session_target;
CREATE INDEX CONCURRENTLY run_placement_session_target ON hub.run_placement (session_id, target);
