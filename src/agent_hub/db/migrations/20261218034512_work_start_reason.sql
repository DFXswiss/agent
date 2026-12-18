-- 20261218034512_work_start_reason: Record why a central work start waits and the disk it needs
-- requires: 20261217193407_work_start_queue
-- `disk_mib` is the disk the hub derives from the device class and the cores, like `memory_mib`; NULL on a ticket
-- written before this migration. `reason` is the hub's latest judgement of a ticket that has no grant (NULL while
-- granted or before its first judgement); the device monitoring counts the live waiting tickets of a caller by it.
ALTER TABLE hub.work_start ADD COLUMN disk_mib integer CHECK (disk_mib BETWEEN 1 AND 104857600);
ALTER TABLE hub.work_start ADD COLUMN reason text CHECK (reason IN ('turn','busy','disk','moving','refused'));
-- `yield_pool`: the open grant orders the caller's ready agent pool VMs to give their disk (`grant_yield`); a renewal
-- of the grant answers the same order.
ALTER TABLE hub.work_start ADD COLUMN yield_pool boolean NOT NULL DEFAULT false;
CREATE INDEX work_start_waiting_caller ON hub.work_start(caller,created_at)
  WHERE closed_at IS NULL AND target IS NULL;
