-- 20270101220501_audit_agent_dropped: The audit keeps no index of an agent's rows in the order of the chain
-- transaction: none
-- requires: 20261226220601_audit_account_total
--
-- `audit_agent` (`agent_id`, `seq` DESC) served the account audit (`GET /v1/me/audit`) while that list walked the rows
-- of an agent by their `seq`. Since migration `20261226220601_audit_account_total` the list finds them through
-- `audit_account_agent` and `audit_account_agent_month` alone (`agent_hub.audit.query.account_statement`), and no other
-- statement of the hub names `agent_id` of the audit. Every audit row of an agent still wrote an entry into it.
--
-- `DROP INDEX CONCURRENTLY` blocks no writer and cannot run in a transaction block: `agent-hub migrate` runs this file
-- after the transaction of the other pending files (`agent_hub.db.migrate`). An index holds no data of its own:
-- dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_agent;
