-- 20270101210300_event_expiry_kinds: the indexes the widened retention of the events reads (ADR-3022)
-- requires: 20270101210000_event_retention_rules
-- requires: 20261226200200_event_expiry_index
-- transaction: none
--
-- `event_expiry_kinds` holds the events of the four kinds of `hub.event_expired` in the order they were stored and
-- replaces `event_expiry`, which holds two of them; `event_expiry_operation` the parameters and results of operations
-- for `hub.prune_expired_operation_events`, which goes on from its position. Each new index is built first.
--
-- `CONCURRENTLY` blocks no writer of `hub.event`, and the file is safe to run again after an interruption
-- (`agent_hub.db.migrate`). An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.event_expiry_kinds;
CREATE INDEX CONCURRENTLY event_expiry_kinds ON hub.event (received_at, scope_id, scope_seq)
  WHERE kind IN ('session.hook', 'platform.read', 'session.tool', 'workvm.run');
DROP INDEX CONCURRENTLY IF EXISTS hub.event_expiry_operation;
CREATE INDEX CONCURRENTLY event_expiry_operation ON hub.event (received_at, scope_id, scope_seq)
  WHERE kind IN ('operation.params', 'operation.result');
DROP INDEX CONCURRENTLY IF EXISTS hub.event_expiry;
