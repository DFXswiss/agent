-- 20261219213156_work_start_granted_at: the time a work start was granted, so the hub counts what it granted on a device since the device measured its disk
-- requires: 20261218034512_work_start_reason
--
-- #1855 (the measured disk, contracts/changes/DISK-MEASURED.md): a device's measured figures hold what its VMs may
-- still take, but not a work start the hub granted after they were measured - its VM may not exist yet, or not in the
-- next heartbeat. The hub counts the disk of every grant since the device's capacity last changed
-- (`agent_hub.scheduler.diskroom.reservations`); a grant judged again loses its time, a closed one keeps it. Nullable
-- and without a default: no rewrite of the table, no row scan, the existing rows count nothing.
ALTER TABLE hub.work_start ADD COLUMN granted_at timestamptz;
