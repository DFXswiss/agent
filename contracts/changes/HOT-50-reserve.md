# HOT-50 reserve – contract changes

ADR-027 section 3 (additive). Producer: the guest `GET /v1/metrics` (`agent_guest.metrics`); consumers: the runner's
room check of a placement (`agent_runner.vm.room`, ADR-364 addendum 1) and its metric sampler
(`agent_runner.metrics`, 08-monitoring.md).

## `guest/objects.json#/$defs/vm_metrics`: optional memory health of the VM (additive)

The runner placed sessions into a VM until the next one did not fit, with no reserve; the VM of 2026-12-01 21:22 had
1.0 of 7.7 GiB available and memory pressure, and nothing outside the VM showed it. The guest is the one place that
sees the kernel's view. New optional properties (absent = the source is missing, e.g. a kernel without PSI):

| Property | Type | Meaning |
|---|---|---|
| `mem_pressure_some_avg10`, `mem_pressure_some_avg60` | number 0-100 | `/proc/pressure/memory` line `some`: percent of the time at least one task stalled on memory |
| `mem_pressure_full_avg10`, `mem_pressure_full_avg60` | number 0-100 | line `full`: percent of the time all non-idle tasks stalled on memory |
| `oom_kills` | count | `oom_kill` of `/proc/vmstat`: processes the kernel ended for lack of memory since boot |
| `swap_total_bytes`, `swap_used_bytes` | count | `SwapTotal`, `SwapTotal - SwapFree` of `/proc/meminfo` |

An older runner reads only the fields it knows, so the roll-out has no order. A runner reading an older guest finds
the fields absent and judges the room by the memory alone. The journal body `metrics` refers to the same definition.

Fixtures: `valid/memory-health.json`, `invalid/pressure-over-100.json` under `fixtures/guest/metrics.response/`.
`tests/platform/contracts/test_ctr02.py` lists the new nested fields.

## `common.json#/$defs/capacity`: the heartbeat's CPU follows the admission by idle cores (no schema change)

DEVICE-CPU reports `cpu_load_pct > cpu_load_max_pct` exactly when the admission refuses for the CPU, and a CPU
that is short leaves no VM slot free (`vm_slots_free` 0, the hub places elsewhere). Since Release 44 the admission
judges by the idle cores (`admission.Admission.cpu_ok`), not by the load average: at 02:18 UTC a 36-core host had
a load of 38.1 over its bound of 34 with 6.5 cores idle. The heartbeat (`vm.lifecycle.VmManager.report`) therefore
takes the verdict of a session's admission for `vm_slots_free` and for the side of the two numbers
(`vm.capacity.cpu_percents`, `short`): with idle cores left the load is reported at most at the bound, with no core
idle at least one percent over it. A runner without the measurement keeps the former rule. Hub and web are
unchanged: they compare the two numbers as before.
