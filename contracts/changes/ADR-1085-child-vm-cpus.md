# ADR-1085 – contract change (the size of a child's VM)

Additive contract change (ADR-027 section 3) of Review 2 of #1085: the hub names the size of a new VM of every session it causes.
No new route, no new audit action, no new error code, no migration.

- `POST /v1/device/operations`, the answer of an accepted `subagent.request`: optional `child_vm_cpus`, a size of `common.json#/$defs/vm_cpus`.
  It is the `session_vm_cpus` of the child's workgroup, which every entry of `GET /v1/device/state` names as `vm_cpus`.
  The child starts before the next device state lists it, so without the field its runner had no size for a new VM.
- The hub answers the field only to a device that announced the feature `vm.cpus` (`agent_hub.device.features.VM_CPUS`).
  The parser of an older runner refuses unknown fields of this answer, so such a runner gets the answer of before.
- A runner that announced `vm.cpus` keeps the size per child until the device state lists the child.
  A session whose size the hub named nowhere gets only its own or its parent's VM; every other choice is refused `vm_start_failed` `vm_size_invalid` (logged `vm.placement`), never a VM of the pool's size.
- `GET /v1/device/state`, `sessions[].vm_cpus`: the description names the RAM and disk of the row of the device's class (`contracts/vm/packages.json`) instead of 2048 MiB per core; the schema is unchanged.
- Fixtures: `api/device-operations.response/valid/subagent-vm-cpus.json`, `invalid/child-vm-cpus-no-size.json`.
