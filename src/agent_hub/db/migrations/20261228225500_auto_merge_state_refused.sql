-- 20261228225500_auto_merge_state_refused: The waiting refusals of auto-merge by their attempt (ADR-1759 section 3, ADR-1191)
-- requires: 20261211124936_auto_merge
-- requires: 20261214182732_auto_merge_finished
-- transaction: none
--
-- When the GitHub App's installation grants the permission `workflows`, the hub decides again the links that wait
-- `refused` after their own last attempt (`ordered`) was refused for the missing permission
-- (`agent_hub.automerge.granted`). Its statement reads these links by this index, however many links there are,
-- and each one's request by the unique key `merge_request_key_hub`; few links ever wait refused at once.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of a table while it reads it and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).
-- Additive: the previous hub code neither reads nor needs it.

DROP INDEX CONCURRENTLY IF EXISTS hub.auto_merge_state_refused;
CREATE INDEX CONCURRENTLY auto_merge_state_refused ON hub.auto_merge_state (wg_id, ordered)
  WHERE state = 'waiting' AND reason = 'refused' AND facts_key IS NOT NULL;
