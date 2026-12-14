-- 20261214092727_device_vm_class: every device has a class, M6 (sold) or M5 (the operator's own workspace devices)
-- requires: 20261214082227_session_vm_cpus
--
-- Owner decision of 2026-12-14: VM capacity is sold only as class M6 (2 GiB RAM and 15 GiB disk per core); class M5
-- devices stay the operator's own workspace devices, never sold and never charged, for the time being with the interim
-- ratio of 2 GiB RAM and 15 GiB disk per core (configured in contracts/vm/packages.json). The class is a property of the device kept on the hub and set by
-- a platform operator (the route `vm-class` of a platform device, `agent_hub.platform.vm_class`).
--
-- Every existing device and every new one gets M6: the hub stores no verified chip of a device (only `name_hint`, an
-- unsigned proposal of its runner that may be a host name), and M6 is exactly today's behaviour - every VM has 2 GiB
-- RAM per core, and a device serves the workgroups it is assigned to. So nothing placed, sized or charged today changes;
-- an operator marks the workspace devices M5. Every change is additive.

ALTER TABLE hub.device ADD COLUMN vm_class text NOT NULL DEFAULT 'M6'
  CONSTRAINT device_vm_class_check CHECK (vm_class IN ('M6', 'M5'));
