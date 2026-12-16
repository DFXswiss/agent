-- 20261216220500_central_build_device: the rows of the central builds that run on a device, for the occupancy count
-- requires: 20261216134418_central_builds
-- transaction: none
--
-- Every automatic placement counts the work units of its candidate devices under the global audit lock (ADR-1452,
-- `agent_hub.scheduler.occupancy.COUNTS`); one part is the central builds that run on the device: a row `building` or
-- `upload` of the device that is its build's newest. `hub.central_build` is append-only (KONZEPT E-66) and had only the
-- index of its rule (`central_build_rule`), so that part read the whole table for every device of every placement.
-- `central_build_device` holds only the rows of a running build, by device; the check for a newer row of the build
-- reads the primary key.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.central_build and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.central_build_device;
CREATE INDEX CONCURRENTLY central_build_device ON hub.central_build (device_id, id, seq)
  WHERE state IN ('building', 'upload');
