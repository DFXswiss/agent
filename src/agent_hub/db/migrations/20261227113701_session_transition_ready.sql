-- 20261227113701_session_transition_ready: the steps that may have taken a prompt up, by the time the hub received them
-- requires: 20261227113700_session_transition_ready_since
-- transaction: none
--
-- The hub reads every 15 seconds the steps of the last seconds that took a prompt up late
-- (`agent_hub.scheduler.delivery.TAKEN_SQL`). This index holds those steps alone, so the read is a range of their
-- newest ones, whatever the number of the sessions and the length of their history (ADR-1191).
--
-- As in 20261223213041_session_transition_idle: `CREATE INDEX CONCURRENTLY` does not block the writers of the table,
-- runs outside a transaction block (`agent_hub.db.migrate`), and an interrupted build is dropped and built again by the
-- next run. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_transition_ready;
CREATE INDEX CONCURRENTLY session_transition_ready ON hub.session_transition (received_at)
  WHERE ready_since IS NOT NULL;
