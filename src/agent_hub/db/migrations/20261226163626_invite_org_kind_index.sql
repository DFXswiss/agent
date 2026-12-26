-- 20261226163626_invite_org_kind_index: the invitations of one kind of an organization newest first by an index
-- transaction: none
--
-- `GET /v1/orgs/{org}/invites` with `kind` and without `state` lists the invitations of one kind newest first and
-- counts them (`total`, `agent_hub.invites.orgs.listing`, ADR-1191). `invite_org` holds every kind of an organization,
-- so a rare kind read all of its invitations to find few. The ID ends the order as the list orders it, in byte order
-- whatever the database's collation.
DROP INDEX CONCURRENTLY IF EXISTS hub.invite_org_kind;
CREATE INDEX CONCURRENTLY invite_org_kind ON hub.invite (org_id, kind, created_at DESC, id COLLATE "C" DESC)
  WHERE org_id IS NOT NULL;
