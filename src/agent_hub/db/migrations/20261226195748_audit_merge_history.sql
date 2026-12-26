-- 20261226195748_audit_merge_history: the decision history of a merge request counted from an index alone (ADR-1191)
-- requires: 20261218203702_audit_target_action
-- transaction: none
--
-- `GET /v1/orgs/{org}/audit` names the number of the rows `pr.merge_request` of one target, at most 1001
-- (`agent_hub.audit.query.history_count`). A row of `hub.audit` read from the table is one random read on a cold cache,
-- so the count reads a partial index that holds only these rows and every column its conditions name.
--
-- Its predicate states `seq > 0`, true of every row, which the window of one action does not state
-- (`agent_hub.audit.query.target_window_statement`): so the page of the history keeps its own index,
-- `audit_org_target_action_newest`, in every plan.
--
-- `CREATE INDEX CONCURRENTLY` blocks no writer. An index holds no data of its own: dropping one removes no row
-- (KONZEPT E-66).
DROP INDEX CONCURRENTLY IF EXISTS hub.audit_merge_history;
CREATE INDEX CONCURRENTLY audit_merge_history ON hub.audit (org_id, target_id, (- seq))
  INCLUDE (seq, at, wg_id, actor_id)
  WHERE action = 'pr.merge_request' AND org_id IS NOT NULL AND target_id IS NOT NULL AND seq > 0;
