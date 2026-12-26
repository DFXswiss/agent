-- 20261226000100_work_placement_session: The placements of a session on a device, for the samples of its placed work VM (ML-18)
-- transaction: none
-- requires: 20261222222426_work_placement
--
-- The device that holds a work VM the hub placed there samples it under the VM's session, which may run on another
-- device. The hub takes such a sample only when it placed a work VM of that session on the pushing device
-- (`agent_hub.outbox.handlers_metrics.PLACED_ON`, `PLACED_MANY`), also once the placement ended: the VM is sampled while
-- it goes. `work_placement_session` answers that by one probe per session.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.work_placement and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.work_placement_session;
CREATE INDEX CONCURRENTLY work_placement_session ON hub.work_placement (session_id, target);
