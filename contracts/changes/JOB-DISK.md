# JOB-DISK – contract changes

ADR-027 section 3 (additive), `docs/platform/spec/08-monitoring.md` section 4.1.
Storage: hub migration `20261226224500_job_disk.sql` (the column `disk` of `hub.job_memory`).

- The body of the outbox item `job_memory` (`outbox/objects.json#/$defs/body_job_memory`) gets the optional `disk` (`#/$defs/job_disk`): what the virtual disks of the work VM did during the job, read ten times a second inside the VM.
- `GET /v1/monitoring/job` answers it as `disk`, null for a job without it.
- `api/device-state.response.json`: `report_job_disk`, always true from this hub; absent from an older hub.

## Versions side by side

- The answer of `workvm-job memory` in the VM is unchanged, so a runner of any version reads it from a work image of any version.
- The record has its own command `workvm-job disk` (job helper version 11).
  An older helper refuses it, and the job keeps its timeline without `disk`.
- A runner asks for the record and names `disk` only while its device state carries `report_job_disk`, so hub and runner may be released in either order.
- Runner rolled back: it never asks, whatever the work image.
- Hub rolled back: the runner stops naming `disk` with the next device state.
  An item it queued before that is refused by the older hub (`request_invalid`), and that job has no timeline; nothing else waits for it.
