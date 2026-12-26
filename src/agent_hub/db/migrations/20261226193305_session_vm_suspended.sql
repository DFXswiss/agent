-- 20261226193305_session_vm_suspended: The suspended sessions by VM, for the program of each session VM (ADR-3028)
-- transaction: none
--
-- A session VM holds the sessions of one program, and a suspended session comes back to its VM. The placement reads the
-- programs of a VM's suspended sessions beside its occupying ones (`agent_hub.scheduler.sessionvms.STATEMENT`), and
-- `session_vm_occupying` holds only the latter: without this index that read would go through every open session of the
-- workgroup. The index holds the suspended sessions that have a VM and nothing else.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.session` and cannot run in a transaction block;
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time. A rerun
-- after an interruption runs every statement again, so the drop at the start removes only an invalid or complete
-- `session_vm_suspended`. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_vm_suspended;
CREATE INDEX CONCURRENTLY session_vm_suspended ON hub.session (vm_id)
  WHERE state = 'suspended' AND vm_id IS NOT NULL;
