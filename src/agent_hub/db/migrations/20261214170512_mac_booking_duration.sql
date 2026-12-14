-- 20261214170512_mac_booking_duration: The longest duration the requests and members that booked or took a Mac booking asked for.
-- requires: 20261214091252_mac_booking
--
-- A booking's `ends_at` is the requested duration from its start (ADR-1106 section 2). While the booking is `pending`
-- its start is not known, so the hub keeps the longest duration of the `mac.request`s and members that booked or took it
-- (`duration_minutes`, never lowered); the start sets `ends_at` to at least the start plus that duration
-- (`agent_hub.macbooking.store`).
-- Null for the bookings made before this column: their start keeps `ends_at` as it is (never before the minimum period).
-- A request names 15 to 10080 minutes, a member 24 to 168 hours.
-- The history trigger of the table keeps the earlier value of the column as well (KONZEPT E-66,
-- `agent_hub.storage.history`).

ALTER TABLE hub.mac_booking ADD COLUMN duration_minutes integer NULL CHECK (duration_minutes BETWEEN 15 AND 10080);

DROP TRIGGER mac_booking_history ON hub.mac_booking;
CREATE TRIGGER mac_booking_history AFTER UPDATE OR DELETE ON hub.mac_booking
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'id', '', 'state,minimum_until,ends_at,ended_at,ended_by,duration_minutes', '');
