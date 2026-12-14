-- 20261214122510_unheld_cost_hour: the consumption of VMs no session held, per hour, device, bearer and VM, with its market price
-- requires: 20261214092727_device_vm_class
--
-- Owner decision of 2026-12-14: every consumption is computed with its USD equivalent, also that of a VM no session
-- held. A `runtime` item names its bearer (`bearer_kind`): a session goes to `reservation_counter` and `cost_hour` as
-- before; a workgroup (its VM idle before its stop), the pushing device (a VM of the warm pool) or a dedicated Mac
-- between tasks goes here (`agent_hub.consumption.unheld`). `resource` and `quantity` as in `reservation_counter`
-- (`held` ms, `vcpu` vCPU-ms, `memory` MiB-ms, `disk` GiB-ms, `mac` ms), `price_id` the market price in force (0: none),
-- priced at read. `vm_class` is the device's stored class when the row's first item of the hour was recorded, NULL for
-- a device without a class (never a fallback class); its CHECK is only the form of a class name (ADR-1085 D16). It is
-- no part of the key: a device has one class at a time, and an operator's change within an hour leaves that hour's
-- row with the class it started with. No row is a charge. Additive: an update only adds, the hub never deletes a row
-- (E-66).

CREATE TABLE hub.unheld_cost_hour (
  hour        timestamptz NOT NULL CHECK (extract(epoch FROM hour) % 3600 = 0),
  device_id   uuid        NOT NULL,
  bearer_kind text        NOT NULL CHECK (bearer_kind IN ('workgroup', 'device', 'mac')),
  bearer_id   text        NOT NULL CHECK (char_length(bearer_id) BETWEEN 1 AND 63),
  org_id      uuid,
  wg_id       uuid,
  vm_id       text        NOT NULL CHECK (char_length(vm_id) BETWEEN 1 AND 63),
  vm_kind     text        NOT NULL CHECK (vm_kind IN ('session', 'work', 'ci', 'mac')),
  vm_class    text        CHECK (vm_class ~ '^[A-Z][A-Z0-9]{0,15}$'),
  resource    text        NOT NULL CHECK (resource IN ('held', 'vcpu', 'memory', 'disk', 'mac')),
  price_id    bigint      NOT NULL CHECK (price_id >= 0),
  quantity    bigint      NOT NULL DEFAULT 0 CHECK (quantity >= 0),
  CHECK ((bearer_kind = 'workgroup') = (wg_id IS NOT NULL)),
  PRIMARY KEY (hour, device_id, bearer_kind, bearer_id, vm_id, resource, price_id)
);

REVOKE ALL ON hub.unheld_cost_hour FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.unheld_cost_hour TO {writer};
