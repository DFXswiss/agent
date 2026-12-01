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
