# MEMORY-HEALTH – contract changes

ADR-027 section 3 (additive), `docs/platform/spec/08-monitoring.md` section 1.

## Guest `GET /v1/metrics`: memory health of the VM (additive)

`guest/objects.json#/$defs/vm_metrics` gets six optional properties: `mem_available_bytes` (`MemAvailable` of
`/proc/meminfo`), `mem_psi_some_avg10` and `mem_psi_full_avg10` (the `avg10` of the lines `some` and `full` of
`/proc/pressure/memory` as a ratio 0..1, the kernel's percent / 100), `mem_psi_some_total_usec` and
`mem_psi_full_total_usec` (their cumulative stall time in microseconds) and `oom_kills_total` (`oom_kill` of
`/proc/vmstat`, the OOM kills since the VM booted). A kernel without PSI or without the `oom_kill` line leaves those
fields out. An older guest sends none of them; the runner then reports the VM's memory health as `unavailable`.
