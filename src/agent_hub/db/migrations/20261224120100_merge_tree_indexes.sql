-- 20261224120100_merge_tree_indexes: The indexes the tree of merge conditions reads by, built concurrently (#2505)
-- requires: 20261214110324_core_pulls
-- requires: 20261218170000_merge_requests
-- requires: 20261222193551_pr_link_auto_merge_pull
-- transaction: none
--
-- `pr_link_auto_merge_by_pull` finds the extra conditions of a pull request's links, `merge_request_newest` the last
-- merge request of a pull request and `core_check_usual` the last successful runs of a check, whose median says how long
-- a running one usually takes, each by one range of its index (ADR-1191, `agent_hub.merging.conditions`).
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of a table while it reads it and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.pr_link_auto_merge_by_pull;
CREATE INDEX CONCURRENTLY pr_link_auto_merge_by_pull ON hub.pr_link_auto_merge (repo_id, number)
  WHERE repo_id IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.merge_request_newest;
CREATE INDEX CONCURRENTLY merge_request_newest ON hub.merge_request (org_id, repo, number, created_at DESC, id DESC);

DROP INDEX CONCURRENTLY IF EXISTS hub.core_check_usual;
CREATE INDEX CONCURRENTLY core_check_usual ON hub.core_check (repo_id, workflow, name, completed_at DESC)
  INCLUDE (started_at)
  WHERE kind = 'check_run' AND conclusion = 'success' AND started_at IS NOT NULL AND completed_at IS NOT NULL;
