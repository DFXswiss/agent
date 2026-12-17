-- 20261216220500_central_build_device: the rows that count as work on a device, for the occupancy count of every placement
-- requires: 20261216134418_central_builds
-- transaction: none
--
-- Every automatic placement counts the work units of its candidate devices under the global audit lock (ADR-1452,
-- `agent_hub.scheduler.occupancy.COUNTS`): the sessions of a device in a state that takes a place, children included,
-- and the central builds that run on it (a row `building` or `upload` of the device that is its build's newest).
-- `session_device_occupying` holds only the sessions in such a state, by device: the count reads the work running now,
-- never the device's history of ended sessions (E-66 keeps every session). `hub.central_build` is append-only (KONZEPT
-- E-66) and had only the index of its rule (`central_build_rule`); `central_build_device` holds only the rows of a
-- running build, by device, and the check for a newer row of the build reads the primary key. Both predicates name the
-- states as `COUNTS` writes them, as literals.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the tables and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.central_build_device;
CREATE INDEX CONCURRENTLY central_build_device ON hub.central_build (device_id, id, seq)
  WHERE state IN ('building', 'upload');

DROP INDEX CONCURRENTLY IF EXISTS hub.session_device_occupying;
CREATE INDEX CONCURRENTLY session_device_occupying ON hub.session (device_id)
  WHERE state IN ('requested', 'vm_assigning', 'vm_ready', 'sandbox_ready', 'agent_starting', 'prompt_delivering',
  'working', 'idle', 'resuming', 'stopping');
