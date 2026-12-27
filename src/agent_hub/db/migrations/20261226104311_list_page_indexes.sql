-- 20261226104311_list_page_indexes: The index the pages of the support releases read by, built concurrently (ADR-1191)
-- requires: 0038_support
-- transaction: none
--
-- `support_release_newest` gives the pages of the support releases (`agent_hub.support.routes`) in their order.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of a table while it reads it and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.support_release_newest;
CREATE INDEX CONCURRENTLY support_release_newest ON hub.support_release (granted_at DESC, wg_id);
