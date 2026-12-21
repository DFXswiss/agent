-- 20261220024001_vm_device_counted_index: the live VMs of a device created or taken since a time, by an index (ADR-1191)
-- requires: 20261220024000_vm_taken_at
-- transaction: none
--
-- `diskroom.reservations` sums per device the disk of its live VMs created or given a workgroup since it measured
-- (`coalesce(taken_at, created_at)`): with this index one probe of the device's few such VMs, never a read of its
-- whole VM history, which keeps every deleted row (ADR-1191; Review 1 of #1855: `vm_device` alone read every row the
-- device ever had). Only live rows.
CREATE INDEX CONCURRENTLY IF NOT EXISTS vm_device_counted ON hub.vm (device_id, (coalesce(taken_at, created_at)))
    WHERE state <> 'deleted';
