-- 20261226183519_session_device_awaited: the sessions a device was given lately whose VM is not known yet, for the reservations of every placement (ADR-1191, ADR-2928)
-- transaction: none
--
-- Every placement reads what the hub promised on its candidate devices (`agent_hub.scheduler.diskroom.RESERVED_SQL`).
-- Since ADR-2928 a placed session without a VM reserves room for 120 seconds from its placement, so the read filters
-- the pending sessions by `coalesce(placed_at, created_at)`. `session_device_pending` (device, workgroup) does not hold
-- that time: the read fetched every pending session of every candidate from the table, and at 302 devices the plan's
-- estimate passed `jit_above_cost`, so the server compiled the statement anew on every call. With this index the read
-- finds the few sessions of the last two minutes per device, and the columns it reads of them stand in the index, so a
-- vacuumed page of the table is not read for them.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_device_awaited;
CREATE INDEX CONCURRENTLY session_device_awaited ON hub.session (device_id, (coalesce(placed_at, created_at)))
  INCLUDE (wg_id, parent_session_id, state, placed_at, created_at)
  WHERE vm_id IS NULL AND state IN ('requested', 'vm_assigning', 'vm_ready', 'sandbox_ready', 'agent_starting',
  'prompt_delivering', 'working', 'idle', 'resuming', 'stopping');
