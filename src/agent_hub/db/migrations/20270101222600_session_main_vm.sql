-- 20270101222600_session_main_vm: the main sessions of a VM (ADR-4681 section 8)
-- transaction: none
-- requires: 20270101185100_session_rest_checks
--
-- The deletion of a VM ends what an earlier main session on it kept open: its files can no longer exist. The report of
-- the deletion names the VM alone, so the hub reads the tasks of its main sessions (`agent_hub.tasks.signals`). The
-- index holds the main sessions that have a VM, so the read never touches the history of the device.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block.
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time, and a
-- rerun after an interruption runs every statement again, so the drop in front of the index removes only an invalid or
-- complete index of this file, never a row (KONZEPT E-66). Additive: the previous hub code neither reads nor needs it.

DROP INDEX CONCURRENTLY IF EXISTS hub.session_main_vm;
CREATE INDEX CONCURRENTLY session_main_vm ON hub.session (vm_id)
  WHERE depth = 0 AND vm_id IS NOT NULL;
