-- 20261214082227_session_vm_cpus: every workgroup names the size of its session VM in packages of 1 core and 2 GiB (1, 2, 4, 8 or 12)
-- requires: 20261212181624_outbox_receipt_relay_key
--
-- A Lima VM is sold only in packages of 1 CPU core and 2 GiB RAM, in the offered sizes 1, 2, 4, 8 and 12
-- (`sizes` of contracts/vm/packages.json, 13-work-vm.md section 2). The hub
-- owns the size of a workgroup's session VM: `session_vm_cpus` is sent with every session of the device state as
-- `vm_cpus` (`agent_hub.sessions.device_state`). Every existing workgroup gets 4, the device default of today (4 cores,
-- 8 GiB). The column default 4 serves only the projection of the signed membership log, which inserts the row of a new
-- workgroup and carries no size; the request that creates a workgroup names the size, which the hub stores in the same
-- transaction (`agent_hub.workgroups.session_vm`). Every change is additive.

ALTER TABLE hub.wg ADD COLUMN session_vm_cpus integer NOT NULL DEFAULT 4
  CONSTRAINT wg_session_vm_cpus_check CHECK (session_vm_cpus IN (1, 2, 4, 8, 12));
