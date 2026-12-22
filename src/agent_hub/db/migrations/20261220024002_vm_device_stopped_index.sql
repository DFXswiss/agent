-- 20261220024002_vm_device_stopped_index: the stopped VMs of a device, by an index (ADR-1191)
-- transaction: none
--
-- `diskroom.reservations` reserves the disk of every stopped session VM an occupying session names (review 2 of #1855:
-- the measured figures leave a stopped VM out, and the session restarts it). With this index one probe of the device's
-- few stopped VMs, never a read of its whole VM history, which keeps every deleted row; each is then probed for an
-- occupying session by `session_vm_occupying`. Only stopped rows.
CREATE INDEX CONCURRENTLY IF NOT EXISTS vm_device_stopped ON hub.vm (device_id) WHERE state = 'stopped';
