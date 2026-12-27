-- 20261226193305_session_vm_indexes: The sessions the choice of a session VM reads beside the ones on the VMs (ADR-3028)
-- transaction: none
--
-- The placement reads for every session VM of a workgroup which sessions belong to it
-- (`agent_hub.scheduler.sessionvms.STATEMENT`). The ones on a VM now have `session_vm_occupying`; three small partial
-- indexes hold the others, so no read goes through all open or all recently ended sessions of the workgroup:
-- - `session_vm_suspended`: the suspended sessions by VM; they come back to it, so it stays with their program;
-- - `session_vm_pending`: the sessions placed on a device whose VM is not known yet, by workgroup;
-- - `session_join_failed`: the failed sessions by the VM the hub named for them, for a VM that refused one.
--
-- `session_vm_awaited` takes the place of `session_device_awaited` (20261226183519), with the same key and the same
-- condition. The reservations of every placement (`agent_hub.scheduler.diskroom.RESERVED_SQL`) ask a session without a
-- VM for its program and for `join_vm_id` as well; with its ID, its task and that column in the index they still read
-- no page of the table for it. At 302 devices with 20,000 such sessions that is 8 instead of 12 ms. The old index is
-- dropped after the new one is there, which serves the statement of the previous hub code too.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.session` and cannot run in a transaction block;
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time. A rerun
-- after an interruption runs every statement again, so the drop before each removes only an invalid or complete index of
-- that name. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_vm_suspended;
CREATE INDEX CONCURRENTLY session_vm_suspended ON hub.session (vm_id)
  WHERE state = 'suspended' AND vm_id IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.session_vm_pending;
CREATE INDEX CONCURRENTLY session_vm_pending ON hub.session (wg_id, device_id)
  WHERE vm_id IS NULL AND device_id IS NOT NULL AND state IN ('requested', 'vm_assigning');

DROP INDEX CONCURRENTLY IF EXISTS hub.session_join_failed;
CREATE INDEX CONCURRENTLY session_join_failed ON hub.session (join_vm_id, ended_at)
  WHERE state = 'failed' AND join_vm_id IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.session_vm_awaited;
CREATE INDEX CONCURRENTLY session_vm_awaited ON hub.session (device_id, (coalesce(placed_at, created_at)))
  INCLUDE (wg_id, parent_session_id, state, placed_at, created_at, id, task_id, join_vm_id)
  WHERE vm_id IS NULL AND state IN ('requested', 'vm_assigning', 'vm_ready', 'sandbox_ready', 'agent_starting',
  'prompt_delivering', 'working', 'idle', 'resuming', 'stopping');
DROP INDEX CONCURRENTLY IF EXISTS hub.session_device_awaited;
