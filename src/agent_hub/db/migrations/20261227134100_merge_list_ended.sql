-- 20261227134100_merge_list_ended: The ended rows of the merge lists in the order of their lists (ADR-1191, #2857)
-- requires: 20261218170000_merge_requests
-- requires: 20261218190121_merge_managers
-- transaction: none
--
-- A page of the ended merge requests, revoked merge grants or ended merge managers and its total (at most 10,001 rows)
-- each read the first entries of one of these indexes and pass no live row, however many there are
-- (`agent_hub.merging.pages`). The live requests have `merge_request_wg_live` already.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of a table while it reads it and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.merge_request_wg_ended;
CREATE INDEX CONCURRENTLY merge_request_wg_ended ON hub.merge_request (wg_id, created_at DESC, id DESC)
  WHERE state IN ('merged', 'refused', 'cancelled', 'failed');

DROP INDEX CONCURRENTLY IF EXISTS hub.merge_grant_wg_revoked;
CREATE INDEX CONCURRENTLY merge_grant_wg_revoked ON hub.merge_grant (wg_id, set_at DESC, id DESC)
  WHERE revoked_at IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.merge_manager_org_ended;
CREATE INDEX CONCURRENTLY merge_manager_org_ended ON hub.merge_manager (org_id, set_at DESC, id DESC)
  WHERE ended_at IS NOT NULL;
