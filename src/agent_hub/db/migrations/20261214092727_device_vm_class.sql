-- 20261214092727_device_vm_class: every device gets a class, a name of the catalogue contracts/vm/packages.json
-- requires: 20261214082227_session_vm_cpus
--
-- Owner decision of 2026-12-14: VM capacity is sold only as class M6; the devices of class M5 stay the operator's own
-- workspace devices, never sold and never charged. Sizes, RAM and disk of each class are configured in the catalogue
-- (contracts/vm/packages.json), never here. The class is a property of the device kept on the hub and decided by the
-- operator (ADR-1085 D15): `20261214163000_device_class_from_chip` derives it once from the device's chip, and a platform
-- operator sets another one (the route `vm-class` of a platform device, `agent_hub.platform.vm_class`).
--
-- Here every existing device gets M6, exactly today's behaviour (2 GiB RAM per core, every assigned workgroup), so
-- nothing placed, sized or charged changes. The CHECK is only the form of a class name (ADR-1085 D16: a new class is an
-- entry of the catalogue and needs no migration; `agent_hub.vm_size.CLASS_FORMAT`). Every change is additive.

ALTER TABLE hub.device ADD COLUMN vm_class text NOT NULL DEFAULT 'M6'
  CONSTRAINT device_vm_class_check CHECK (vm_class ~ '^[A-Z][A-Z0-9]{0,15}$');
