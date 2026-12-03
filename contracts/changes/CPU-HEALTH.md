# CPU-HEALTH – contract changes

ADR-027 section 3 (additive), `docs/platform/spec/08-monitoring.md` sections 1 and 6. Delivered in the same pull
request as JOB-TIMELINE (`JOB-TIMELINE.md`). Storage: hub migration `0074_cpu_health.sql` (the CPU columns of
`metric_sample` and the CPU rollups; additive). Names, units and states follow the memory inside VMs (the platform
overview's change): the pressure in percent 0..100 like the kernel reports it, the light `ok`/`tight`/`full`, and no
vCPU column of its own (the platform overview's change carries the configured vCPUs).

## Guest `GET /v1/metrics`: CPU health of the VM (additive)

`guest/objects.json#/$defs/vm_metrics` gets three optional properties: `cpu_total_usec` (the time of all CPUs - busy,
idle and iowait - in microseconds; with `cpu_usage_usec` it gives the busy share between two samples),
`cpu_psi_some_avg10` (the `avg10` of the `some` line of `/proc/pressure/cpu` in percent 0..100) and
`cpu_psi_some_total_usec` (its stall time in microseconds). A kernel without PSI leaves the pressure out; an older guest
sends none of them, and the runner then reports the VM's CPU health as `unavailable`. The guest version for these
fields is not written by hand: under ADR-491 it follows from the change file
`src/agent_guest/contract_changes/CPU-HEALTH.json` (`python scripts/guest_version.py` reports 0.34.0 with it).

## Metric samples: CPU health of VMs and work VMs (additive)

`outbox/objects.json#/$defs/metric_sample` and `api/objects.json#/$defs/metric_sample` (the overview's `latest` and the
live `metrics` frames) get optional properties: `cpu_busy_ratio` (0..1, null for the first sample of a VM),
`cpu_job_busy_ratio` (work VMs: the busy share of the vCPUs its jobs may use, vCPUs - 1 as #374's slice quota, 0..1,
computed by the runner; null when unknown), `cpu_psi_some_avg10` (percent 0..100), `cpu_psi_some_total_usec`
(counter), `load1` and `cpu_probe` (`ok`, `unavailable`, null). An older runner sends none of them; an older hub refuses
a `metrics` item that carries them (`request_invalid`), so the hub is rolled out before the runner.
`api/monitoring-series.request.json`, `api/device-workgroup-metrics.*`, the sessions' `get_metrics`
(`mcp/objects.json`) and `agent-platform monitoring --metric` accept the five CPU metrics (`cpu_busy_ratio`,
`cpu_job_busy_ratio`, `cpu_psi_some_avg10`, `cpu_psi_some_total_usec`, `load1`).

## Overview: CPU state of every VM (additive)

`api/monitoring-overview.response.json`: every item of `vms` and `workvms` gets the optional `cpu_state`
(`api/objects.json#/$defs/cpu_state`: `ok`, `tight`, `full` or null). An older hub omits it.

## Live `metrics` frames: CPU state of the sample (additive)

`ws/sse/objects.json#/$defs/data_metrics`: an item of a VM or work VM gets the optional `cpu_state` of that sample, so
the web replaces the badge together with the values. An older hub omits it; the web then keeps the item's state of the
last overview read. Fixtures `fixtures/ws/sse/metrics/valid/cpu-state.json`, `invalid/cpu-state-unknown.json`.
