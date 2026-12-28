-- 20261227062147_session_wg_vm_active: the open sessions of a workgroup by VM, newest activity first (ADR-1191, V57, #2854)
-- requires: 20261222182519_session_active_order
-- transaction: none
--
-- The page of the unassigned entries of the monitoring overview (`agent_hub.monitoring.read.unassigned`,
-- `part=unassigned`) lists the open sessions without a listed VM, the most recently active first. The walk of
-- `session_wg_active` passed every open session on a listed VM to find them: at 20,001 sessions on listed VMs up to
-- 103 ms of the statement alone with empty caches. This partial index holds the open sessions of each workgroup by VM
-- ('' for the sessions without one, as `hub.session_open_count` names them) in the order of the list, so the page reads
-- the sessions of the VMs the counts name as not listed, and the sessions on the VMs of a page by the same key.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.session` and cannot run in a transaction block: see
-- `20261226121500_task_wg_closed` for its two scans, its waits and a rerun after an interruption. The drop at the
-- start removes only an invalid or complete `session_wg_vm_active`; an index holds no data of its own (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_wg_vm_active;
CREATE INDEX CONCURRENTLY session_wg_vm_active
  ON hub.session (wg_id, (COALESCE(vm_id, '')), active_at DESC, id DESC) WHERE ended_at IS NULL;
