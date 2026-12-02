# MEMORY-HEALTH – contract changes

ADR-027 section 3 (additive), `docs/platform/spec/08-monitoring.md` section 1. Storage: hub migration
`0066_memory_health.sql` (the memory columns of `metric_sample` and `metric_rollup`, the table `hub.job_memory`, the
outbox receipt kind `job_memory`) and runner migration `0058_job_memory.sql` (the outbox item kind `job_memory`); both
additive.

## Guest `GET /v1/metrics`: memory health of the VM (additive)

`guest/objects.json#/$defs/vm_metrics` gets six optional properties: `mem_available_bytes` (`MemAvailable` of
`/proc/meminfo`), `mem_psi_some_avg10` and `mem_psi_full_avg10` (the `avg10` of the lines `some` and `full` of
`/proc/pressure/memory` as a ratio 0..1, the kernel's percent / 100), `mem_psi_some_total_usec` and
`mem_psi_full_total_usec` (their cumulative stall time in microseconds) and `oom_kills_total` (`oom_kill` of
`/proc/vmstat`, the OOM kills since the VM booted). A kernel without PSI or without the `oom_kill` line leaves those
fields out. An older guest sends none of them; the runner then takes MemAvailable as `mem_total_bytes` - `mem_used_bytes`
(which every guest already measures inside the VM as MemTotal - MemAvailable) and reports pressure and OOM kills as
null.

## Metric samples: memory health of VMs and work VMs (additive)

`outbox/objects.json#/$defs/metric_sample` and `api/objects.json#/$defs/metric_sample` (the overview's `latest` and
the live `metrics` frames) get eight optional properties: `mem_total_bytes`, `mem_available_bytes`,
`mem_psi_some_avg10`, `mem_psi_full_avg10` (ratios 0..1), `mem_psi_some_total_usec`, `mem_psi_full_total_usec`,
`oom_kills_total` (counters) and `mem_probe` (`ok`, `unavailable`, null). An older runner sends none of them; an older
hub refuses a `metrics` item that carries them (`request_invalid`), so the hub is rolled out before the runner. An
older web ignores them. `api/monitoring-series.request.json`, `api/device-workgroup-metrics.request.json` and
`.response.json`, the sessions' `get_metrics` (`mcp/objects.json`, both metric enums) and `agent-platform monitoring
--metric` accept the seven new metrics.

## Overview: memory alerts (additive)

`api/monitoring-overview.response.json`: every item of `vms` and `workvms` gets the optional list `memory_alerts`
(`api/objects.json#/$defs/memory_alerts`: `available_low`, `pressure`, `oom_kill`; empty when nothing is flagged). An
older hub omits it.

## Outbox item `job_memory` and `GET /v1/monitoring/job` (new)

`enums/outbox-item-kinds.json` and the `item_kind` of `audit/outbox.rejected.json` get `job_memory`; its body
`outbox/job_memory.json` (`outbox/objects.json#/$defs/body_job_memory`, points `#/$defs/job_memory_point`) is the
memory timeline of one ended job of a work VM. An older hub refuses the kind (`request_invalid`), so the hub is rolled
out before the runner. New endpoint `GET /v1/monitoring/job?id=` (`api/monitoring-job.{request,response}.json`, row in
`api/INDEX.json`, table `tests/platform/contracts/spec/endpoints-memory-health.json`) with the read-log action
`read.monitoring.job` (`enums/audit-actions.json`, `audit/read.monitoring.job.json`).
