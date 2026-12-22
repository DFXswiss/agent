-- 20261219213157_work_start_granted_at_index: the grants of a device since a time, by an index (ADR-1191)
-- requires: 20261219213156_work_start_granted_at
-- transaction: none
--
-- `diskroom.reservations` sums per device the disk of the grants since its capacity last changed: with this index one
-- probe of the device's few grants after that time, never a scan of the start history (ADR-1191). Only granted rows.
CREATE INDEX CONCURRENTLY IF NOT EXISTS work_start_granted_at ON hub.work_start (caller, granted_at)
    WHERE granted_at IS NOT NULL;
