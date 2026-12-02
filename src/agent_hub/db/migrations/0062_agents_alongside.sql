-- 0062_agents_alongside: any number of orchestrators per user (ADR-MULTI; 11-agent-access.md section 2).
--
-- A confirmation no longer revokes the user's other agents, so the unique index that allowed one `confirmed` or
-- `active` agent per user goes. Existing rows stay as they are: active agents stay active, revoked ones stay revoked
-- with their reason, and `replaces` keeps naming the agent an earlier confirmation replaced.

DROP INDEX IF EXISTS hub.agent_one_per_user;
