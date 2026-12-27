-- 20261227143911_credit_entry_refilled: the bookings that ended an organization's used up credit, by their time
-- transaction: none
--
-- A session paused for model quota waits also while the credit of its organization is used up. The hub reads since when
-- it no longer is (`agent_hub.scheduler.delivery`, `_PAID_SINCE`) for every such session it measures and with every step
-- it stores. This index holds those bookings alone (the start credit of a new account ends no wait), so the read is its
-- newest entry of the organization, however long the history (ADR-1191).
--
-- As in 20261223213041_session_transition_idle: `CREATE INDEX CONCURRENTLY` does not block the writers of the table,
-- runs outside a transaction block (`agent_hub.db.migrate`), and an interrupted build is dropped and built again by the
-- next run. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.credit_entry_refilled;
CREATE INDEX CONCURRENTLY credit_entry_refilled ON hub.credit_entry (org_id, at)
  WHERE kind <> 'start'
    AND amount_micro_usd > 0 AND balance_micro_usd > 0 AND balance_micro_usd - amount_micro_usd <= 0;
