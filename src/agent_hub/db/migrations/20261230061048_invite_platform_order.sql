-- 20261230061048_invite_platform_order: the indexes of the platform invitations hold the whole order of their list
--
-- `GET /v1/platform/invites` orders the invitations by `created_at` and, among those of one moment, by the bytes of
-- their ID, and a search reads at most 250 of them for a page (`agent_hub.events.views.SCAN`,
-- `agent_hub.platform.invites.source`). `invite_platform` and `invite_platform_by` hold the time alone, so PostgreSQL
-- read and sorted every invitation of the moment a page touched, however many there were. These two hold the ID as
-- well: a page is one range of them, forwards or backwards, and reads its rows and no other.
--
-- The two of before stay: the previous hub code asks for all invitations without the condition below, so only
-- `invite_platform` serves it. A later migration drops them, once no hub in use asks that way.
--
-- `created_at > '-infinity'` is true of every row. Only the list of all invitations states it, so PostgreSQL never
-- walks this index for the invitations of one user and leaves out those of everybody else on the way.
--
-- The build holds back writes of `hub.invite` while it reads the table: only people write invitations, one at a time,
-- and 50,000 of them are read in a fraction of a second. A migration outside a transaction cannot name a collation in
-- quotes (`agent_runner.store.migration_files`), so this one runs as `20261212090638_pr_link_open` did.

CREATE INDEX invite_platform_order ON hub.invite (created_at DESC, id COLLATE "C" DESC)
  WHERE scope = 'platform' AND kind = 'user' AND created_at > '-infinity';
CREATE INDEX invite_platform_by_order ON hub.invite (created_by, created_at DESC, id COLLATE "C" DESC)
  WHERE scope = 'platform' AND kind = 'user';
