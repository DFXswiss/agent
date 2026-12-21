# ADR-1872 – contract change (the hub's order of the running session VMs)

Additive contract change (ADR-027 section 3): the hub names which running session VMs of a device take a new session of a workgroup and in which order.
No new route, no new audit action, no new error code, no migration, no new device feature.

- `GET /v1/device/state`: optional top-level `session_vm_order`, an object by workgroup ID of `{order, withheld}`, each a list of VM IDs (`common.json#/$defs/vm_id`).
  The hub decides it by its soft target of open sessions per VM of a package (today 12 for 4 cores and 8192 MiB) from what it stores already: the running VMs of the device, their occupying sessions and the newest sample of each VM and session (`agent_hub.placement.density`).
  It reads them in one statement for the whole device, and only while the device has a session in `sessions`; else the object is empty.
- The runner takes the running VMs of `order` first, in that order, then the other running VMs of the workgroup by ID.
  It passes the `withheld` ones over (`passed_over=<vm>:withheld`) and takes them, in that order, only when no stopped or new VM can be had for any reason.
  While one is there it stops no VM of another workgroup for a slot unless none of them has room, so the order never refuses or evicts a session the order by ID would have placed.
  Every VM still passes its room check before it is taken.
- The hub judges a VM against the placement's reserve (the larger of 2048 MiB and 25 % of its RAM); the `mem_reserve_bytes` of a sample is the monitoring light's 10 % and can only raise it.
  The runner decides nothing of it (rule E-76, ADR-820).
- An older runner reads past the unknown top-level field, as it did with `default_cpus` and `test_rule`, and keeps the order by VM ID; a runner without the field from an older hub does the same.
- The runner metric `agent_runner_vm_room_checks_total` gains the result `withheld`, and the line `runner.vm.placement` the optional field `hub_order`.
- Fixtures: `api/device-state.response/valid/session-vm-order.json`, `invalid/session-vm-order-not-a-vm.json`.
