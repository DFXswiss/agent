-- 20261226103100_agent_user_live: the live agents of a user, newest first, for the first page of the list of agents
-- requires: 0010_agent_access
-- transaction: none
--
-- `GET /v1/me/agents?state=live` (`agent_hub.agents.listing`) answers a page of the user's confirmed and active agents and
-- their total. A user has few of them, while the revoked ones grow with every orchestrator session: without this index
-- the read walks the user's whole history in `agent_user` to find them. Its cost follows the confirmed
-- and active agents alone.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table while it reads it, and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one
-- statement at a time (`agent_hub.db.migrate`). A build that was interrupted leaves an invalid index and the version
-- unrecorded; the next run drops the index and builds it again. An index holds no data of its own: dropping one
-- removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.agent_user_live;
CREATE INDEX CONCURRENTLY agent_user_live ON hub.agent (user_id, created_at DESC, id DESC)
  WHERE state IN ('confirmed', 'active');
