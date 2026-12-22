# WORKVM-CAP – at most 256 distinct work VMs per `metrics` item and per push

Restricting change of the outbox item `metrics` (task 01a298c9, owner decision of 2026-12-22, pull request #1912).

- `outbox/objects.json#/$defs/body_metrics`: the samples of one item name at most 256 distinct work VMs (`entity_kind`
  `workvm`). The hub refuses an item of more as `request_invalid` (`agent_hub.outbox.bodies.METRICS_WORKVMS`); the
  JSON schema cannot count distinct values, so the rule stands in the description.
- `POST /v1/device/outbox`: the hub locks the distinct work VM IDs of a push's new `metrics` items that have no newest
  row within the raw retention, without waiting, before any other step, and ends the push before the first new item that names a work VM another push holds now, or
  that would take the push over 256 distinct work VMs; the answer's `acked_through` then names the item before it and the results stop there, as after a reseal. The runner
  pushes the rest from `acked_through` on, as it always does; no new status and no new field.
- The runner cuts its `metrics` items at 256 distinct work VMs (`agent_runner.metrics.outbox.items_of`). An older
  runner sends more only on a device that runs more than 256 work VMs at once (the count ceiling `vm.capacity.max_vms`
  allows that on the largest hosts); the hub refuses such an item, so the runners are updated before the hub.
- The value: the largest measured within 100 ms for every request and statement at production's row counts that also
  leaves room in the database's shared lock table (pull request #1912, details).
