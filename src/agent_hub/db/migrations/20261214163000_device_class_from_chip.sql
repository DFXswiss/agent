-- 20261214163000_device_class_from_chip: the class of every existing device is derived once from its chip and stored; sizes up to 16 cores.
-- requires: 20261214122510_unheld_cost_hour
--
-- ADR-1085 D15, D16: the class of a device is stored in `hub.device.vm_class` and decided by the operator, not by the
-- device. It is derived once from the chip family of the hardware name the runner reported (`hub.device.name_hint`,
-- for example "Mac Studio M5 Ultra" -> M5; the `chips` of contracts/vm/packages.json, where today each class is named
-- after its one chip, so the chip family is the class): here for every existing device,
-- for a new device at its first hardware report (`agent_hub.device.name_hint.record_name`). A later hardware name never
-- changes it; a platform operator sets another class (`agent_hub.platform.vm_class`).
--
-- No existing device is left without a class: a device whose hardware name names no chip of a class (a host name, an
-- older chip, none at all) keeps M6, the class it has, as the operator's choice, so it goes on receiving VMs exactly as
-- before. Only a device enrolled from now on whose first hardware name names no chip of a class has none (NULL) and
-- gets no new VM until an operator sets one, so `vm_class` becomes nullable and loses its default.
--
-- `hub.wg.session_vm_cpus`: class M5 offers 16 cores, so the CHECK of `20261214082227_session_vm_cpus` becomes the outer
-- bound 1 to 16; which sizes an organization may order is checked against the catalogue
-- (`agent_hub.workgroups.session_vm`). Every change is additive.

ALTER TABLE hub.device ALTER COLUMN vm_class DROP NOT NULL;
ALTER TABLE hub.device ALTER COLUMN vm_class DROP DEFAULT;
UPDATE hub.device SET vm_class = substring(name_hint FROM '\m(M[0-9]+)\M')
  WHERE substring(name_hint FROM '\m(M[0-9]+)\M') IN ('M6', 'M5');

ALTER TABLE hub.wg DROP CONSTRAINT wg_session_vm_cpus_check;
ALTER TABLE hub.wg ADD CONSTRAINT wg_session_vm_cpus_check CHECK (session_vm_cpus BETWEEN 1 AND 16);
