-- 20270102163000_session_named_vm: The VM the hub names for every session it places (ADR-5880, rule E-113)
-- requires: 20261226193304_session_join_vm
--
-- A device chooses no VM any more: the hub names one in every order that starts or continues a session
-- (`agent_hub.scheduler.vmnames`). `hub.session.named_vm_id` holds that name: an existing VM of `hub.vm`, or the ID the
-- hub made for a VM the device still has to make. It is written with the placement, follows the VM a runner of an older
-- release reports, and changes when that VM is deleted or replaced. `join_vm_id` keeps its meaning: the running VM a
-- session joined, which charges the device nothing. No foreign key: a new VM has no row before its device reports it.
-- The previous hub code neither writes nor reads the column.
--
-- The open sessions get the VM they are on, else the one they were named for - none that the hub knows as another
-- device's or another workgroup's: such a session has no name, as one placed without a VM has none. A VM that is deleted
-- or replaced stays as the name: it is no order any more, and the hub names the next one right after its start, with
-- every rule of a placement (the job `scheduler.reschedule`, `agent_hub.scheduler.vmnames.follow_all`). Few rows: only
-- sessions that have not ended.

ALTER TABLE hub.session ADD COLUMN named_vm_id text NULL;

UPDATE hub.session s SET named_vm_id = coalesce(s.vm_id, s.join_vm_id)
  WHERE s.ended_at IS NULL AND coalesce(s.vm_id, s.join_vm_id) IS NOT NULL
    AND NOT EXISTS (SELECT 1 FROM hub.vm v WHERE v.id = coalesce(s.vm_id, s.join_vm_id)
      AND (v.device_id IS DISTINCT FROM s.device_id OR v.wg_id IS DISTINCT FROM s.wg_id));
