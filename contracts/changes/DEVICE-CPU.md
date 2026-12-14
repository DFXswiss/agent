# DEVICE-CPU – the device card shows RAM and CPU, the capacity warning names its reason

ADR-027 section 3 (additive), the CPU and free-memory part of ADR-364 step F1.
No vector changes: the signed
enrollment bodies keep the five base counters (`vm.capacity.Capacity.heartbeat`), only the heartbeat carries the new
counters.
The guest validates no part of `$defs/capacity` (`scripts/guest_version.py`), so its version stays.

- `common.json#/$defs/capacity` gains three optional counters a runner reports in its heartbeat
  (`vm.lifecycle.VmManager.report`):
  - `memory_free_mib`: the RAM a new VM may take now as far as the memory goes, whatever the CPU (the room of
    `vm.capacity.compute` before the CPU cut, `Capacity.memory_free_mib`), at most `vm_memory_budget_mib` (what idle
    work VMs give back may count beyond what they really use); since 2026-12-03 (DFXswiss/agent#523) less the RAM of
    the work and CI VMs waiting in the device's queue (`Admission.queued_mib`, never below 0), so the hub places new
    sessions on another device while this one has a queue - a standing queue can therefore show the warning; since
    CAPACITY-STATE.md (2026-12-04) the room before the queue again, the queue reported on its own and named as the
    warning's reason;
  - `cpu_load_pct`: the host's 1-minute load average per core in whole percent (100 = every core busy);
  - `cpu_load_max_pct`: the admission's bound for that load in whole percent (`CPU_LOAD_MAX_PERCENT`, else about 1-2
    cores stay free, `vm.capacity.host_cpu_ratio`).
    The load is rounded to the side of the admission's verdict
    (`vm.capacity.cpu_percents`), so `cpu_load_pct > cpu_load_max_pct` exactly when the admission refuses for the CPU.
- Hub: the heartbeat (`stream/ws.py`) accepts the three counters, the device lists pass them on
  (`scheduler/core.py` `Capacity.json`), and `capacity_low` follows the runner's rule when they are reported: the CPU
  over the bound or `memory_free_mib * 10 < vm_memory_budget_mib`; else, as before, `vm_slots_free * 10 <
  vm_slots_total`.
  A current runner without a ready golden (KOR-67) therefore no longer shows "capacity low": its
  memory and CPU are not short, it only has no room for the hub's placement yet (`vm_slots_free` 0, as before).
- Web: the device card shows a memory and a CPU bar and the badge with its reason and an (i)
  (`ui/screens/devices/Capacity.tsx`).
- Fixtures: `ws/device/heartbeat` valid `cpu-load`, invalid `cpu-load-fraction` and `memory-free-negative`;
  `api/org-devices.response` valid `cpu-load`.

Roll-out: hub first, then runners.
An older hub closes a heartbeat with an unknown capacity counter (1008); an older
runner sends none of them and is judged by its slots as before; an older web client ignores them.

**Closed by [E-71.md](E-71.md) (ADR-819, 2026-12-08).**
`cpu_load_pct`, `cpu_load_max_pct`, the reason `cpu` of the
capacity warning, `cpu_use` of the device rows and the CPU bar against the bound end there: the load average is not
the use of the CPU, and the bound was a ranking of the runner's own.
A runner reports `cpu_use_pct` and
`memory_use_pct` instead, and the device rows carry `load`.
`memory_free_mib` stays as described above; it no longer
moves a session to another device, because nothing but the load score orders the devices.
