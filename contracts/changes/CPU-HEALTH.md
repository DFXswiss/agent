# CPU-HEALTH – contract changes

ADR-027 section 3 (additive), `docs/platform/spec/08-monitoring.md` sections 1 and 6. Delivered in the same pull
request as JOB-TIMELINE (`JOB-TIMELINE.md`).
Storage: hub migration `20261210090918_cpu_health.sql` (the CPU columns of
`metric_sample` and the CPU rollups; additive).
Names, units and states follow the memory inside VMs (the platform
overview's change): the pressure in percent 0..100 like the kernel reports it, the light `ok`/`tight`/`full`, and no
vCPU column of its own (the platform overview's change carries the configured vCPUs).

## Guest `GET /v1/metrics`: CPU health of the VM (additive)

`guest/objects.json#/$defs/vm_metrics` gets three optional properties: `cpu_total_usec` (the time of all CPUs - busy,
idle and iowait - in microseconds; with `cpu_usage_usec` it gives the busy share between two samples),
`cpu_psi_some_avg10` (the `avg10` of the `some` line of `/proc/pressure/cpu` in percent 0..100) and
`cpu_psi_some_total_usec` (its stall time in microseconds).
A kernel without PSI leaves the pressure out; an older guest
sends none of them, and the runner then reports the VM's CPU health as `unavailable`.
The guest version for these
fields is not written by hand: under ADR-491 it follows from the change file
`src/agent_guest/contract_changes/CPU-HEALTH.json` (0.35.0 when it was recorded, on a base with the platform
overview's change file `FLEET.json`; `python scripts/guest_version.py` derives the version of the current tree).

## Metric samples: CPU health of VMs and work VMs (additive)

`outbox/objects.json#/$defs/metric_sample` and `api/objects.json#/$defs/metric_sample` (the overview's `latest` and the
live `metrics` frames) get optional properties: `cpu_busy_ratio` (0..1, null for the first sample of a VM),
`cpu_job_busy_ratio` (work VMs: the busy share of the vCPUs its jobs may use, vCPUs - 1 as #374's slice quota, 0..1,
computed by the runner; null when unknown), `cpu_psi_some_avg10` (percent 0..100), `cpu_psi_some_total_usec`
(counter), `load1` and `cpu_probe` (`ok`, `unavailable`, null).
An older runner sends none of them; an older hub refuses
a `metrics` item that carries them (`request_invalid`), so the hub is rolled out before the runner.
`api/monitoring-series.request.json`, `api/device-workgroup-metrics.*`, the sessions' `get_metrics`
(`mcp/objects.json`) and `agent-platform monitoring --metric` accept the five CPU metrics (`cpu_busy_ratio`,
`cpu_job_busy_ratio`, `cpu_psi_some_avg10`, `cpu_psi_some_total_usec`, `load1`).

## Series: the memory inside VMs and work VMs (additive)

The memory inside a VM or work VM that the platform overview's change (`FLEET.md`, hub migration
`0072_sample_vm_values`) stores per sample becomes a series with the rollups' retention (90 days; hub migration
`20261210090918_cpu_health` adds the rollup columns): `api/monitoring-series.request.json`,
`api/device-workgroup-metrics.*`, the sessions' `get_metrics` (`mcp/objects.json`) and
`agent-platform monitoring --metric` accept `guest_mem_total_bytes`, `guest_mem_available_bytes`, `swap_total_bytes`,
`mem_psi_some_avg10`, `mem_psi_full_avg10`, `mem_psi_some_avg60`, `mem_psi_full_avg60` (gauges: average per bucket)
and `oom_kills` (counter: newest value per bucket).
The reserve, the light and the alarms stay in the samples (no
series).
An older hub refuses these metrics (`request_invalid`); the
answer's form is unchanged.
Fixtures `fixtures/api/monitoring-series.request/valid/memory-inside.json`,
`invalid/memory-state.json`, `fixtures/api/device-workgroup-metrics.request/valid/memory-pressure.json`,
`fixtures/api/device-workgroup-metrics.response/valid/oom-kills.json`.

## Overview: CPU state of every VM (additive)

`api/monitoring-overview.response.json`: every item of `vms` and `workvms` gets the optional `cpu_state`
(`api/objects.json#/$defs/cpu_state`: `ok`, `tight`, `full` or null).
An older hub omits it.

## Live `metrics` frames: CPU state of the sample (additive)

`ws/sse/objects.json#/$defs/data_metrics`: an item of a VM or work VM gets the optional `cpu_state` of that sample, so
the web replaces the badge together with the values.
An older hub omits it; the web then keeps the item's state of the
last overview read.
Fixtures `fixtures/ws/sse/metrics/valid/cpu-state.json`, `invalid/cpu-state-unknown.json`.
