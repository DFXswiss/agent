-- 0070_agents_alongside: any number of orchestrators per user (ADR-432; 11-agent-access.md section 2).
--
-- A confirmation no longer revokes the user's other agents, so the unique index that allowed one `confirmed` or
-- `active` agent per user goes. Existing rows stay as they are: active agents stay active, revoked ones stay revoked
-- with their reason, and `replaces` keeps naming the agent an earlier confirmation replaced.
--
-- The generation of an agent stays unique per user (the log rules and the certificates name an agent by it): the
-- index `agent_user_gen` of 0026 on `(user_id, gen)` becomes unique and takes over that part of the dropped index.

DROP INDEX IF EXISTS hub.agent_one_per_user;
DROP INDEX hub.agent_user_gen;
CREATE UNIQUE INDEX agent_user_gen ON hub.agent (user_id, gen) WHERE gen IS NOT NULL;
