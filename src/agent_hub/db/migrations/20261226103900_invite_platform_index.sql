-- 20261226103900_invite_platform_index: the platform invitations newest first by an index, all and per creator
-- transaction: none
--
-- `GET /v1/platform/invites` lists the platform's user invitations newest first and counts them (`total`,
-- `agent_hub.platform.invites.listing`), an inviter all of them, a user without the role its own (ADR-1191). No index
-- held them: every page read and sorted the whole table with the invitations of every organization. Invitations of the
-- same moment are few; PostgreSQL orders those of a page by their ID.
DROP INDEX CONCURRENTLY IF EXISTS hub.invite_platform;
CREATE INDEX CONCURRENTLY invite_platform ON hub.invite (created_at DESC)
  WHERE scope = 'platform' AND kind = 'user';

DROP INDEX CONCURRENTLY IF EXISTS hub.invite_platform_by;
CREATE INDEX CONCURRENTLY invite_platform_by ON hub.invite (created_by, created_at DESC)
  WHERE scope = 'platform' AND kind = 'user';
