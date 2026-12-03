-- 0064_device_vm_queue: the VM start queue of every device (VM-QUEUE; 08-monitoring.md section 4.2, 02-data-model.md
-- section 2.8; 2026-12-02).
--
-- A device sample (`metrics` outbox item) carries the device's VM start queue (`vm_queue`): the waiting VM starts per
-- kind and the oldest of them with task, requested size, since when and the reason of the last refusal. The hub keeps
-- the newest queue of every device only (`ts` the time of its sample; an older sample never replaces a newer one), for
-- the platform admins' view of the devices. A device whose runner does not report the queue has no row: the queue reads
-- "not available", never empty.
--
-- Additive: the previous hub code starts on this schema and never reads the table.

CREATE TABLE hub.device_vm_queue (
  device_id uuid        PRIMARY KEY REFERENCES hub.device (id) ON DELETE CASCADE,
  ts        timestamptz NOT NULL,
  counts    jsonb       NOT NULL CHECK (jsonb_typeof(counts) = 'object'),
  entries   jsonb       NOT NULL CHECK (jsonb_typeof(entries) = 'array')
);

REVOKE ALL ON hub.device_vm_queue FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.device_vm_queue TO {writer};
