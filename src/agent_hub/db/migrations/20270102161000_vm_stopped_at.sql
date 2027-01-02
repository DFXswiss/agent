-- 20270102161000_vm_stopped_at: since when a VM is stopped, as its device reported it
-- requires: 20261220024000_vm_taken_at
--
-- A stopped workgroup VM keeps its disk and the golden it was cloned from (ADR-093 section 1). `hub.vm.state_at` is the
-- device time of the newest report, and a device reports a stopped VM again with every change of what holds it, so that
-- column does not say since when the VM is stopped. `agent_hub.outbox.handlers_vm` sets this one to the time of the
-- report that brought the VM to `stopped`, keeps it while the VM stays stopped and clears it with any other state.
-- Nullable and without a default: no rewrite of the table, no row scan. A VM that was stopped before this migration has
-- no value until its next stop: the hub does not know the time and names none.
ALTER TABLE hub.vm ADD COLUMN stopped_at timestamptz;
