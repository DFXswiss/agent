-- 20261230061049_invite_platform_replaced: drops the two indexes of the platform invitations that hold their time alone
-- transaction: none
-- requires: 20261226220600_invite_platform_index
-- requires: 20261230061048_invite_platform_order
--
-- `invite_platform_order` and `invite_platform_by_order` begin with the columns of these two and hold the same rows, and
-- the one list that read these two (`agent_hub.platform.invites.source`) reads them. An index holds no data of its own: dropping one removes no row
-- (KONZEPT E-66). A migration outside a transaction runs after every one inside (`agent_hub.db.migrate`), so a new
-- database, which builds the two only then, drops them as well.

DROP INDEX CONCURRENTLY IF EXISTS hub.invite_platform;
DROP INDEX CONCURRENTLY IF EXISTS hub.invite_platform_by;
