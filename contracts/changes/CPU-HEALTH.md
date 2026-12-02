# CPU-HEALTH and DEVICE-LOAD – contract changes

ADR-027 section 3 (additive), `docs/platform/spec/08-monitoring.md` sections 1, 4.1 and 6. Delivered in the same pull
request as MEMORY-HEALTH (`MEMORY-HEALTH.md`), so the job timeline's point is changed before any release. Storage:
hub migration `0067_cpu_health.sql` (the CPU, host and job columns of `metric_sample`, the CPU rollups and the
`device_load` object; additive).

## Guest `GET /v1/metrics`: CPU health of the VM (additive)

`guest/objects.json#/$defs/vm_metrics` gets four optional properties: `cpu_count` (the vCPUs, the `cpu<N>` lines of
`/proc/stat`, 1..1024), `cpu_total_usec` (the time of all CPUs - busy, idle and iowait - in microseconds; with
`cpu_usage_usec` it gives the busy share between two samples), `cpu_psi_some_avg10` (the `avg10` of the `some` line of
`/proc/pressure/cpu` as a ratio 0..1) and `cpu_psi_some_total_usec` (its stall time). A kernel without PSI leaves the
pressure out; an older guest sends none of them, and the runner then reports the VM's CPU health as `unavailable`.
`agent_guest.__version__` 0.29.0 names the digest of these contracts (develop took 0.22.0 to 0.28.0).

## Metric samples: CPU health, host share, current job, device load (additive)

`outbox/objects.json#/$defs/metric_sample` and `api/objects.json#/$defs/metric_sample` get optional properties:

- VM and work VM (CPU-HEALTH): `cpu_busy_ratio` (0..1, null for the first sample of a VM), `cpu_psi_some_avg10`,
  `cpu_psi_some_total_usec` (counter), `load1`, `vcpus`, `cpu_probe` (`ok`, `unavailable`, null);
- VM and work VM (DEVICE-LOAD): `host_mem_bytes` (what the VM holds of the device's RAM) and `host_cpu_ratio` (cores of
  the device its VZ process uses);
- work VM (DEVICE-LOAD): `job_id` (`j-…` of the newest running command), `job_kind` (`exec`, `browse`, `test`, `ci`,
  `unknown` - what runs is no job the runner knows: a browser or login VM, or a VM it took up after a restart before
  it saw that no command of before still runs -, null) and `job_started_at` - no command text;
- device (DEVICE-LOAD): `device_load` (`#/$defs/device_load`: `ram` in bytes - total, wired, workvm, sessionvm, lima,
  runner, system, unassigned, cache, free - and `cpu` in cores - cores, workvm, sessionvm, lima, runner, system,
  unassigned, free).

An older runner sends none of them; an older hub refuses a `metrics` item that carries them (`request_invalid`), so the
hub is rolled out before the runner. `api/monitoring-series.request.json`, `api/device-workgroup-metrics.*`, the
sessions' `get_metrics` (`mcp/objects.json`) and `agent-platform monitoring --metric` accept the five CPU metrics
(`cpu_busy_ratio`, `cpu_psi_some_avg10`, `cpu_psi_some_total_usec`, `load1`, `vcpus`); the host share, the job and the
device load are read from the newest sample only (no series).

## Overview: status of every VM (additive)

`api/monitoring-overview.response.json`: every item of `vms` and `workvms` gets the optional `status`
(`api/objects.json#/$defs/vm_status`: `memory` and `cpu`, each `ok`, `tight`, `at_limit` or null), every item of
`sessions` the optional `vm_id` (the workgroup VM the session lives in, null without one). An older hub omits them.
A work VM's `status` adds the optional `job_busy_ratio` (0..1 or null): the busy share of the vCPUs its jobs may use
(vCPUs - 1, #374), the figure its CPU level was judged on.

## Live `metrics` frames: status and memory alerts of the sample (additive)

`ws/sse/objects.json#/$defs/data_metrics`: an item of a VM or work VM gets the optional `status`
(`api/objects.json#/$defs/vm_status`) and `memory_alerts` of that sample, so the web replaces the badge together with
the values. An older hub omits them; the web then keeps the item's status of the last overview read. Fixtures
`fixtures/ws/sse/metrics/valid/status.json`, `invalid/status-unknown.json`.

## Job timeline: the job's CPU time (changed before release)

`outbox/objects.json#/$defs/job_memory_point` and the `samples` of `api/monitoring-job.response.json` get a sixth value,
`job_cpu_usec` (`cpu.stat usage_usec` of the job's cgroup so far; null when not read): a point is now
`[offset_ms, job_bytes, available_bytes, psi_some_avg10, psi_full_avg10, job_cpu_usec]`. MEMORY-HEALTH introduced the
point in the same pull request; no released runner, hub or web knows the five-value form. The type of each position
(integer offset; integer or null bytes and CPU time; pressures 0..1 or null) is a producer rule the hub checks
(`agent_hub/outbox/bodies.py`, `_point_ok`): the contract whitelist has no `prefixItems` (CTR-02 item 14), and both
schemas' descriptions name the rule.

## Audit `ci.job`: the check's job (additive)

`audit/ci.job.json` (and its copy in `outbox/objects.json#/$defs/body_audit`) gets the optional `job_id` (`j-…` or
null): the job of an ended check in its work VM, which names the check's memory and CPU timeline
(`GET /v1/monitoring/job?id=j-…`). A controller before this change omits it; an older hub refuses a detail that carries
it (closed object), so the hub is rolled out before the runner, as for the samples above. Fixture
`fixtures/audit/ci.job/valid/ended-job.json`.
