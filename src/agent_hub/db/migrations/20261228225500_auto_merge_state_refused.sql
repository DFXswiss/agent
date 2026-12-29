-- 20261228225500_auto_merge_state_refused: The refusals for the missing permission workflows and the links of their attempts (ADR-1759 section 3, ADR-1191)
-- requires: 20261211124936_auto_merge
-- requires: 20261214182732_auto_merge_finished
-- requires: 20261218170000_merge_requests
-- transaction: none
--
-- When the GitHub App's installation grants the permission `workflows`, the hub decides again the links that wait
-- `refused` after their own last attempt (`ordered`) was refused for the missing permission
-- (`agent_hub.automerge.granted`). Its statement reads these refusals by `merge_request_workflows_refused`, which holds
-- only the hub's requests refused with `workflows_permission_missing`, and the link of each one's attempt by
-- `auto_merge_state_ordered`, under the key of the hub's request (`auto-` and the attempt).
--
-- Neither index names a column a decision of auto-merge changes on its link except `ordered`, which changes only when a
-- new attempt is ordered: every other write of the decision (`agent_hub.automerge.store`, on `POST /v1/device/pr-watch`)
-- stays an update within its page (HOT) and writes no entry into an index.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of a table while it reads it and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).
-- Additive: the previous hub code neither reads nor needs them.

DROP INDEX CONCURRENTLY IF EXISTS hub.merge_request_workflows_refused;
CREATE INDEX CONCURRENTLY merge_request_workflows_refused ON hub.merge_request (wg_id, idempotency_key)
  WHERE actor_kind = 'hub' AND state = 'refused' AND reason = 'workflows_permission_missing';

DROP INDEX CONCURRENTLY IF EXISTS hub.auto_merge_state_ordered;
CREATE INDEX CONCURRENTLY auto_merge_state_ordered ON hub.auto_merge_state (wg_id, textcat('auto-', ordered::text))
  WHERE ordered IS NOT NULL;
