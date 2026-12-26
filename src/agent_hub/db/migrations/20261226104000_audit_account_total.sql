-- 20261226104000_audit_account_total: the account audit counted and found from indexes alone (ADR-1191)
-- requires: 0084_audit_time_window
-- transaction: none
--
-- `GET /v1/me/audit` names the number of its rows, at most 10001, and finds the rows of its page by their `seq`
-- (`agent_hub.audit.query.account_statement`): a user with few rows walked the audit of everyone else to find them. A
-- row of `hub.audit` read from the table is one random read on a cold cache, so both read two partial indexes that hold
-- exactly the rows of the list with their `seq`:
--
-- - `audit_account_own`: the rows outside any organization that no agent and no device wrote, by their actor.
-- - `audit_account_agent`: the rows of agents. It takes the place of `audit_agent_at`, which only this list read, so an
--   audit row of an agent costs no further index entry.
--
-- Neither holds the spread rows of moves, which no list answers (`agent_hub.audit.query.HIDDEN`).
--
-- An index holds no data of its own: dropping one removes no row (KONZEPT E-66).
DROP INDEX CONCURRENTLY IF EXISTS hub.audit_account_own;
CREATE INDEX CONCURRENTLY audit_account_own ON hub.audit (actor_id, at) INCLUDE (seq)
  WHERE org_id IS NULL AND agent_id IS NULL AND actor_kind <> 'device'
    AND NOT (action = 'task.rank' AND coalesce(detail ->> 'cause', '') = 'spread');

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_account_agent;
CREATE INDEX CONCURRENTLY audit_account_agent ON hub.audit (agent_id, at) INCLUDE (seq)
  WHERE agent_id IS NOT NULL AND NOT (action = 'task.rank' AND coalesce(detail ->> 'cause', '') = 'spread');

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_agent_at;
