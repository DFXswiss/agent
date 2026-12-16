-- 20261216141431_operation_routed_window_indexes: the indexes of the routed operations of a device, open and finished within the window, built concurrently
-- requires: 20261216122457_central_channel
-- transaction: none
--
-- The desired state lists a device's operations routed to a central executor that are open or finished within the
-- last hour (`agent_hub.central.device_state`, `ROUTED`, the field `routed` of the section `central`). The index
-- `operation_routed` (device, decision time) of migration `20261210111730_central_executor` holds every routed
-- operation of the device: at one million of them the read took 165 ms (2026-12-16, KONZEPT E-87,
-- tests/platform/hub/operations/test_central_transfers_timing.py). `operation_routed_open` holds only the open ones in
-- the order the list names them, `operation_routed_finished` the routed ones by their end, so each half of the list is
-- a range of its own index, bounded by the page and by the hour.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.operation while it reads it and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement
-- at a time (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next
-- run drops the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT
-- E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.operation_routed_open;
CREATE INDEX CONCURRENTLY operation_routed_open ON hub.operation (device_id, decided_at, id)
  WHERE executor_id IS NOT NULL AND state IN ('accepted', 'executing');

DROP INDEX CONCURRENTLY IF EXISTS hub.operation_routed_finished;
CREATE INDEX CONCURRENTLY operation_routed_finished ON hub.operation (device_id, finished_at)
  WHERE executor_id IS NOT NULL;
