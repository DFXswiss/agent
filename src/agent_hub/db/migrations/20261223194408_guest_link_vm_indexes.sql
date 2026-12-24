-- 20261223194408_guest_link_vm_indexes: the live links of one VM are read by two partial indexes, so a code that lapsed unused is never read again (ML-06, #2235)
-- requires: 20261223113814_guest_link
--
-- `20261223113814_guest_link` read the live links of one VM of a device by `guest_link_vm`, which held every link that
-- had not ended, also each code that lapsed unused: a code is never written again once its `enroll_expires_at` passed,
-- so such rows stayed in that index, and a sign-in or an end of the VM read and locked every one of them. The store
-- (`agent_hub.guestlink.store`, `_LIVE_OF_VM`) now reads the live links by two partial indexes instead: the enrolled
-- link that has not ended by `guest_link_vm_enrolled` (at most one per VM), and the codes that may still sign in by
-- `guest_link_vm_pending`, from the time they end on, so a lapsed code is never read and never written.
--
-- `hub.guest_link` is read only while the switch `guest_hub_link` is on and holds few rows, so the indexes are built
-- inside the transaction of the pending files: the old index goes and both new ones come in one step, and a statement
-- never finds the live links without an index. An index holds no data of its own: dropping one removes no row
-- (KONZEPT E-66).

DROP INDEX hub.guest_link_vm;
CREATE INDEX guest_link_vm_enrolled ON hub.guest_link (device_id, vm_id)
  WHERE ended_at IS NULL AND enrolled_at IS NOT NULL;
CREATE INDEX guest_link_vm_pending ON hub.guest_link (device_id, vm_id, enroll_expires_at)
  WHERE ended_at IS NULL AND enrolled_at IS NULL;
