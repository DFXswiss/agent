-- 20261218125813_admission_pending_and_release_marks: partial indexes of the pending sessions and the release marks per device, for the central work start admission
-- transaction: none
--
-- A central work start admission (`POST /v1/device/work-start`, `agent_hub.capacity.starts`) reads the candidate
-- devices of the workgroup (`agent_hub.scheduler.load._rows`) and, where it asks a move, how many releases the source
-- device was asked lately (`agent_hub.capacity.rebalance.requested_lately`). Both walked a device's session rows that
-- the read then discards (ADR-1191; at the volume of `tests/platform/hub/capacity/test_work_start_timing.py`, 10.2 ms
-- and 5.0 ms of a `moving` admission of 74 ms):
--
-- - `session_device_pending`: the pending sessions of `_rows` - a session in a state that takes a place
--   (`agent_hub.scheduler.occupancy.OCCUPYING`, written here and in the read as the same literal list so the planner
--   can use it) without a VM yet, by device and workgroup. The read went through `session_device_occupying` and
--   fetched every occupying session of every candidate (about 20,000 heap pages for 302 devices) to count the few
--   without a VM.
-- - `session_release_requested`: the sessions whose release was asked, by device and time of the request. The read
--   went through `session_device` and fetched every session the device ever ran (KONZEPT E-66 keeps them) to find
--   the releases of the last round.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_device_pending;
CREATE INDEX CONCURRENTLY session_device_pending ON hub.session (device_id, wg_id)
  WHERE vm_id IS NULL AND state IN ('requested', 'vm_assigning', 'vm_ready', 'sandbox_ready', 'agent_starting',
  'prompt_delivering', 'working', 'idle', 'resuming', 'stopping');

DROP INDEX CONCURRENTLY IF EXISTS hub.session_release_requested;
CREATE INDEX CONCURRENTLY session_release_requested ON hub.session (device_id, release_requested_at)
  WHERE release_requested_at IS NOT NULL;
