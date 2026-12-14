-- 20261214163000_device_class_from_chip: a device's class follows its chip unless an operator chose one; sizes up to 16 cores.
-- requires: 20261214122510_unheld_cost_hour
--
-- ADR-1085 D15, D16: the class of a device is the class whose `chips` (contracts/vm/packages.json) name the chip
-- family of the hardware name its runner reports (`hub.device.name_hint`, for example "Mac Studio M5 Ultra"), or the
-- class a platform operator chose (`hub.device.vm_class`, `agent_hub.platform.vm_class`); a device of a chip no class
-- names has no class and gets no new VM (`agent_hub.vm_size.class_sql`). So `vm_class` becomes the operator's choice
-- and may be NULL.
--
-- No existing device is reassigned: a device whose hardware name names a chip of a class (M6 or M5) follows its chip
-- (NULL); every other existing device keeps the class it has, M6, as the operator's choice, so it goes on receiving VMs
-- exactly as before; only a device enrolled from now on without a known chip gets none until an operator chooses.
--
-- `hub.wg.session_vm_cpus`: class M5 offers 16 cores, so the CHECK of `20261214082227_session_vm_cpus` becomes the outer
-- bound 1 to 16; which sizes an organization may order is checked against the tables (`agent_hub.workgroups.session_vm`).
-- Every change is additive.

ALTER TABLE hub.device ALTER COLUMN vm_class DROP NOT NULL;
ALTER TABLE hub.device ALTER COLUMN vm_class DROP DEFAULT;
UPDATE hub.device SET vm_class = NULL WHERE substring(name_hint FROM '\m(M[0-9]+)\M') IN ('M6', 'M5');

ALTER TABLE hub.wg DROP CONSTRAINT wg_session_vm_cpus_check;
ALTER TABLE hub.wg ADD CONSTRAINT wg_session_vm_cpus_check CHECK (session_vm_cpus BETWEEN 1 AND 16);
