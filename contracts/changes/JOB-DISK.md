# JOB-DISK – contract changes

ADR-027 section 3 (additive), `docs/platform/spec/08-monitoring.md` section 4.1.
Storage: hub migration `20261226224500_job_disk.sql` (the column `disk` of `hub.job_memory`).

The body of the outbox item `job_memory` (`outbox/objects.json#/$defs/body_job_memory`) gets the optional `disk`
(`#/$defs/job_disk`): what the virtual disks of the work VM did during the job, read once a second inside the VM.
`GET /v1/monitoring/job` answers it as `disk`, null for a job without it.

An older hub refuses the key (`request_invalid`), so the hub is rolled out before the runner.
A runner sends it only from a job helper of version 10; a job of an older work image has none.
