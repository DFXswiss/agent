# VM-QUEUE – the VM start queue of a device

Additive changes (ADR-027 section 3).
`docs/platform/spec/08-monitoring.md` section 4.2, `05-runner.md` section 3.8,
`02-data-model.md` section 2.8.

- `outbox/objects.json#/$defs/metric_sample`: the optional `vm_queue` (`#/$defs/vm_queue`), on a device sample only
  (the hub refuses it on any other sample): `counts` (`session`, `work`, `ci`: every waiting VM start and every session
  hold of the device's admission) and `entries`, the oldest of them (at most 100), oldest first, each
  `#/$defs/vm_queue_entry`: `kind` (`session`, `work`, `ci`), `task_id` (UUID or null: none or not known, a login VM),
  `memory_mib`, `cpus` (1-1024 or null), `since` and `reason` - the reason of its last refusal, one of the admission's
  reasons `cpu`, `memory`, `disk`, `macos`, `turn` (`agent_runner.admission.REASONS`, the same list #396 names with
  their numbers), or null before the first look and while nothing the admission judges holds it back, and `hold`
  (true for a session the device refused: the hub places its next attempt, here or on another device; one hold per
  task).
  No name, no title, no text.
- Fixtures: `fixtures/outbox/metrics/valid/vm-queue.json`, `invalid/vm-queue-reason-unknown.json`,
  `invalid/vm-queue-counts-missing.json`.
- Hub storage: migration `0068_device_vm_queue` (`hub.device_vm_queue`, the newest queue per device; runtime state,
  not exported).
  The read `agent_hub.monitoring.vm_queue.queues` serves it with `ts` and `stale`; the platform overview
  of devices and VMs for platform admins (#385, `GET /v1/platform/fleet`) carries it per device once that endpoint is on
  `develop` - this change adds no endpoint of its own.

Rollout: hub first (migration `0068_device_vm_queue`, then the code).
An older hub refuses a whole `metrics` item whose
device sample carries `vm_queue` (`request_invalid`), so the runner follows the hub.
