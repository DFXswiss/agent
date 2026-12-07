# JOB-TIMELINE – contract changes

ADR-027 section 3 (additive), `docs/platform/spec/08-monitoring.md` section 4.1. Storage: hub migration
`0084_cpu_health.sql` (the table `hub.job_memory` and the outbox receipt kind `job_memory`) and runner migration
`0072_job_memory.sql` (the outbox item kind `job_memory`); both additive.

## Outbox item `job_memory` and `GET /v1/monitoring/job` (new)

`enums/outbox-item-kinds.json` and the `item_kind` of `audit/outbox.rejected.json` get `job_memory`; its body
`outbox/job_memory.json` (`outbox/objects.json#/$defs/body_job_memory`, points `#/$defs/job_memory_point`) is the
memory and CPU timeline of one ended job of a work VM. A point is `[offset_ms, job_bytes, available_bytes,
psi_some_avg10, psi_full_avg10, job_cpu_usec]`: the job's `memory.current`, the VM's `MemAvailable`, the VM's memory
pressure (PSI `some`/`full` avg10 in percent 0..100, like the kernel reports it) and the job's `cpu.stat usage_usec` so
far; every value but the offset null for a missed point. The type of each position (integer offset; integer or null
bytes and CPU time; pressures 0..100 or null) is a producer rule the hub checks (`agent_hub/outbox/bodies.py`,
`_point_ok`): the contract whitelist has no `prefixItems` (CTR-02 item 14), and both schemas' descriptions name the
rule. An older hub refuses the kind (`request_invalid`), so the hub is rolled out before the runner. The job's session
is one a work VM sample may name (`handlers_metrics.session_of_workvm`): on the pushing device, or, for a CI check's
job, a session of a workgroup the device is assigned to that registered the pull request (spec 16 section 18.6).

New endpoint `GET /v1/monitoring/job?id=` (`api/monitoring-job.{request,response}.json`, row in `api/INDEX.json`, table
`tests/platform/contracts/spec/endpoints-job-timeline.json`) with the read-log action `read.monitoring.job`
(`enums/audit-actions.json`, `audit/read.monitoring.job.json`). The answer carries the points ordered by offset and what
the clients show of them, computed by the hub (E-58): `cores` (per point, the cores the job used since the point before
it, null where not known) and `summary` (`points`, `missing`, `max_job_bytes`, `min_available_bytes`,
`max_psi_some_avg10`, `max_job_cores`, `peak_bytes` - the cgroup's, else the largest measured bytes - and
`oom_killed`); the web and `agent-platform test show` take them as they are.

## Audit `ci.job`: the check's job (additive)

`audit/ci.job.json` (and its copy in `outbox/objects.json#/$defs/body_audit`) gets the optional `job_id` (`j-…` or
null): the job of an ended check in its work VM, which names the check's timeline (`GET /v1/monitoring/job?id=j-…`). A
controller before this change omits it; an older hub refuses a detail that carries it (closed object), so the hub is
rolled out before the runner. On a device the runner's area (`agent-runner`) is restarted before the CI controller
(`agent-ci`): the area accepts a detail with or without `job_id`, while an area before this change refuses one that
carries it (`request_invalid`, the row is lost). Fixture `fixtures/audit/ci.job/valid/ended-job.json`.
