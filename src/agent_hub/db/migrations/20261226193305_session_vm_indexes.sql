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
