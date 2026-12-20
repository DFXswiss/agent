-- 20261220024000_vm_taken_at: the hub time a VM got its workgroup, so a pool VM a session took counts as promised
--
-- #1855 (contracts/changes/DISK-MEASURED.md): a ready pool VM is reported when the runner fills the pool (`wg_id`
-- NULL), long before a session takes it; the take changes its workgroup but kept only that first time
-- (`created_at`). Between the take and the heartbeat that reports the emptied pool, the hub then counted that VM
-- neither as a pending session's nor as a new VM, and promised the pool VM a second time (review 1 of #1855 at
-- 464e126). `agent_hub.outbox.handlers_vm` sets this column when a VM gets a workgroup, and
-- `agent_hub.scheduler.diskroom.RESERVED_SQL` reserves a VM's disk from it. Nullable and without a default: no
-- rewrite of the table, no row scan; a row without it counts from `created_at`, as before.
ALTER TABLE hub.vm ADD COLUMN taken_at timestamptz;
