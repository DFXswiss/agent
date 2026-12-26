-- 20261226200200_event_expiry_index: the expired events are found through an index of their own, and the index of a session's events without their kind goes (ADR-3022)
-- requires: 20261224191918_event_kind_order
-- transaction: none
--
-- `event_expiry` holds the events of the two kinds with a retention (`20261226200100_bounded_retention`) in the order
-- they were stored, so `hub.prune_expired_events` reads the oldest ones and no other row; the position comes with the
-- time, so the search reads the index alone.
--
-- `event_session_seq (session_id, scope_seq)` served the newest-first pages of a session (`0030_ui_health`). Since
-- the pages are read kind by kind (`agent_hub.events.read`, ADR-1191), every read of a session's events names its
-- kinds and takes `event_session_kind (session_id, kind, scope_seq)`; the older index was only written. The new one is
-- built first.
--
-- `CONCURRENTLY` blocks no writer of `hub.event`, and the file is safe to run again after an interruption
-- (`agent_hub.db.migrate`). An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.event_expiry;
CREATE INDEX CONCURRENTLY event_expiry ON hub.event (received_at, scope_id, scope_seq)
  WHERE kind IN ('session.hook', 'platform.read');
DROP INDEX CONCURRENTLY IF EXISTS hub.event_session_seq;
