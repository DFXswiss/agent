-- 20261225070813_mac_booking_holder_end_reasons: A hold of a booked Mac also ends with its session, its task or its failed request (ADR-1106).
-- requires: 20261214091252_mac_booking
--
-- A hold (`hub.mac_booking_holder`) ended so far only with a move (`moved`), the holder's `mac.release` (`released`) or
-- the booking (`ended`). The hub now also ends the open hold when the holding session ends (`session_ended`), when the
-- holder's task closes (`task_closed`) and when the `mac.request` that took it fails or expires (`request_failed`), so
-- the members' view and the device state never keep a holder that holds nothing (`agent_hub.macbooking.store.end_holds`).
-- The row is never deleted: its `unassigned_at` and `reason` are set, and the history keeps it (KONZEPT E-66).
-- Additive: the check of the reason only widens, added NOT VALID like every check that only widens
-- (20261221090500_audit_wait_writes): every existing row passed the narrower check and new rows are checked at once, so
-- no scan of the table holds its lock. A previous hub never writes the new reasons and reads a reason only to show it.

-- The two partial indexes serve the statements that find the open hold of the ending sessions and of the closing tasks
-- (`end_holds`, on every end of a session and close of a task): only open holds are in them, at most one per live
-- booking, so each statement reads a few index entries whatever the history of the holds (the 100 ms rule of every
-- statement, ADR-1191). The hold a request took is found by `operation_id`, which is UNIQUE already.

ALTER TABLE hub.mac_booking_holder DROP CONSTRAINT mac_booking_holder_reason_check;
ALTER TABLE hub.mac_booking_holder ADD CONSTRAINT mac_booking_holder_reason_check
  CHECK (reason IN ('moved', 'released', 'ended', 'session_ended', 'task_closed', 'request_failed')) NOT VALID;
CREATE INDEX mac_booking_holder_open_session ON hub.mac_booking_holder (session_id) WHERE unassigned_at IS NULL;
CREATE INDEX mac_booking_holder_open_task ON hub.mac_booking_holder (task_id) WHERE unassigned_at IS NULL;
