# DEVICE-VCPU – the capacity names the vCPUs the VMs reserve; the CPU warning follows them

ADR-027 section 3 (additive), ADR-364 addendum 1 (no CPU overcommit). No vector changes: the signed enrollment bodies
keep the five base counters (`vm.capacity.Capacity.heartbeat`), only the heartbeat carries the new counters. The guest
validates no part of `$defs/capacity` (`scripts/guest_version.py`), so its version stays.

- `common.json#/$defs/capacity` gains two optional counters a runner reports in its heartbeat
  (`vm.lifecycle.VmManager.report`, only when the host's cores are known):
  - `vcpus_total`: the vCPUs the VMs of the device may reserve together, its cores minus `HOST_CPU_RESERVE` (2;
    `vm.capacity.vcpu_budget`);
  - `vcpus_reserved`: the vCPUs of every VM that is not stopped, of every kind (workgroup and pool VMs, VMs in flight,
    work, login, browser, test and CI VMs, the warm work VM pool and the build VMs of granted holds; `vm.capacity.
    CpuBook`, `vm.holds`). It is above
    `vcpus_total` only after a deploy onto a device that ran more: nothing running is ended, no new VM starts until the
    sum is back under the budget.
- The runner's admission counts these vCPUs instead of the load, so such a runner no longer sends `cpu_load_max_pct`
  (there is no load bound any more; the setting `CPU_LOAD_MAX_PERCENT` is retired and ignored). It still sends
  `cpu_load_pct`, the measured load, for the monitoring; the descriptions of both say so.
- Hub: the heartbeat (`stream/ws.py`) accepts the two counters, the device lists pass them on (`scheduler/core.py`
  `Capacity.json`), and `capacity_low` follows the runner's rule when they are reported: less than 10 % of the vCPU
  budget free (`(vcpus_total - vcpus_reserved) * 10 < vcpus_total`, a budget of 0 is short) or the memory rule of
  DEVICE-CPU; an older runner is judged by its load and bound as before. The placement orders devices of the same
  level and free slots by their free vCPUs before their free memory (`scheduler.core.ranked`); a current runner's
  `vm_slots_free` already counts only VMs whose memory and vCPUs both fit.
- Web: the device card's CPU bar shows the reserved vCPUs of the budget and the free ones when reported
  (`core/org/devices.ts` `vcpuUse`, `ui/screens/devices/Capacity.tsx`), the load bar of an older runner otherwise.
- Fixtures: `ws/device/heartbeat` valid `vcpus`, invalid `vcpus-reserved-negative`; `api/org-devices.response` valid
  `vcpus`.

Roll-out: hub first, then runners. An older hub closes a heartbeat with an unknown capacity counter (1008); an older
runner sends none of them and is judged by its load as before; an older web client ignores them.
