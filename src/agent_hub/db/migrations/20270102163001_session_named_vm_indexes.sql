-- 20270102163001_session_named_vm_indexes: The sessions of a VM the hub named (ADR-5880)
-- transaction: none
-- requires: 20270102163000_session_named_vm
--
-- - `session_named_open`: the open sessions by the VM the hub named for them, for a VM that is deleted: they get the next
--   one (`agent_hub.scheduler.vmnames.follow`);
-- - `session_named_failed`: the failed sessions by that VM, for a VM its device could not use
--   (`agent_hub.scheduler.sessionvms.STATEMENT`). `session_join_failed` stays for the statement of the previous hub code.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.session` and cannot run in a transaction block;
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time. A rerun
-- after an interruption drops and builds each again. An index holds no data of its own: dropping one removes no row
-- (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_named_open;
CREATE INDEX CONCURRENTLY session_named_open ON hub.session (named_vm_id)
  WHERE ended_at IS NULL AND named_vm_id IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.session_named_failed;
CREATE INDEX CONCURRENTLY session_named_failed ON hub.session (named_vm_id, ended_at)
  WHERE state = 'failed' AND named_vm_id IS NOT NULL;
