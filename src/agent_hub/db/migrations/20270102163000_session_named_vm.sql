-- 20270102163000_session_named_vm: The VM the hub names for every session it places (ADR-5880, rule E-110)
-- requires: 20261226193304_session_join_vm
--
-- A device chooses no VM any more: the hub names one in every order that starts or continues a session
-- (`agent_hub.scheduler.vmnames`). `hub.session.named_vm_id` holds that name: an existing VM of `hub.vm`, or the ID the
-- hub made for a VM the device still has to make. It is written with the placement, follows the VM a runner of an older
-- release reports, and changes when that VM is deleted. `join_vm_id` keeps its meaning: the running VM a session joined,
-- which charges the device nothing. No foreign key: a new VM has no row before its device reports it. The previous hub
-- code neither writes nor reads the column.
--
-- The open sessions get the VM they are on or were named for, and the ones whose VM is deleted the VM that replaced it or
-- the ID of a new one, the same for all sessions of one deleted VM. Few rows: only sessions that have not ended.

ALTER TABLE hub.session ADD COLUMN named_vm_id text NULL;

UPDATE hub.session s SET named_vm_id = coalesce(
    (SELECT CASE WHEN v.state <> 'deleted' THEN v.id
      ELSE coalesce((SELECT n.id FROM hub.vm n WHERE n.id = v.replaced_by AND n.state <> 'deleted'),
        'vm-' || left(md5(v.id || ':next'), 8)) END
      FROM hub.vm v WHERE v.id = coalesce(s.vm_id, s.join_vm_id)),
    s.vm_id, s.join_vm_id)
  WHERE s.ended_at IS NULL AND coalesce(s.vm_id, s.join_vm_id) IS NOT NULL;
