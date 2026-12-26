-- 20261226104000_audit_account_total: the account audit counted and found from indexes alone (ADR-1191)
-- requires: 0084_audit_time_window
-- transaction: none
--
-- `GET /v1/me/audit` names the number of its rows, at most 10001, and finds the rows of its page by their `seq`
-- (`agent_hub.audit.query.account_statement`): it walked the audit of everyone else to find the rows of one account. A
-- row of `hub.audit` read from the table is one random read on a cold cache, so both read partial indexes that hold
-- exactly the rows of the list:
--
-- - `audit_account_own`, `audit_account_own_month`: the rows outside any organization that no device wrote, by their
--   actor.
-- - `audit_account_agent`, `audit_account_agent_month`: the rows of agents. The first takes the place of
--   `audit_agent_at`, which only this list read, so an audit row of an agent costs one further index entry.
--
-- None holds the spread rows of moves, which no list answers (`agent_hub.audit.query.HIDDEN`).
--
-- They order the rows of an account by the UTC day or the UTC month of their `at` and within it by `(- seq)`, the
-- newest first. The page is ordered by `seq` and its window bounds `at`, and neither follows from the other: a row that
-- waited for its place (`agent_hub.audit.readwait`) keeps its old `at` and gets a newer `seq`. So the newest row of
-- each period is one probe, and only the periods that can hold a row of the page are read. The months answer for the
-- months that lie wholly in the window, so an account of many years costs no probe for each of its days; the days
-- answer for the months the window begins and ends in. No other index of `hub.audit` yields these orders.
--
-- An index holds no data of its own: dropping one removes no row (KONZEPT E-66).
DROP INDEX CONCURRENTLY IF EXISTS hub.audit_account_own;
CREATE INDEX CONCURRENTLY audit_account_own ON hub.audit (actor_id, ((at AT TIME ZONE 'UTC')::date), (- seq))
  INCLUDE (at, seq)
  WHERE org_id IS NULL AND actor_kind <> 'device'
    AND NOT (action = 'task.rank' AND coalesce(detail ->> 'cause', '') = 'spread');

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_account_agent;
CREATE INDEX CONCURRENTLY audit_account_agent ON hub.audit (agent_id, ((at AT TIME ZONE 'UTC')::date), (- seq))
  INCLUDE (at, seq)
  WHERE agent_id IS NOT NULL AND NOT (action = 'task.rank' AND coalesce(detail ->> 'cause', '') = 'spread');

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_account_own_month;
CREATE INDEX CONCURRENTLY audit_account_own_month
  ON hub.audit (actor_id, (date_trunc('month', at AT TIME ZONE 'UTC')::date), (- seq))
  INCLUDE (at, seq)
  WHERE org_id IS NULL AND actor_kind <> 'device'
    AND NOT (action = 'task.rank' AND coalesce(detail ->> 'cause', '') = 'spread');

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_account_agent_month;
CREATE INDEX CONCURRENTLY audit_account_agent_month
  ON hub.audit (agent_id, (date_trunc('month', at AT TIME ZONE 'UTC')::date), (- seq))
  INCLUDE (at, seq)
  WHERE agent_id IS NOT NULL AND NOT (action = 'task.rank' AND coalesce(detail ->> 'cause', '') = 'spread');

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_agent_at;
