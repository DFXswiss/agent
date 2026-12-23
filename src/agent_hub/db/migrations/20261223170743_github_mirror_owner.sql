-- 20261223170743_github_mirror_owner: the mirror's rows bound to the owner whose hook speaks for them, and the owner mapping (ADR-2032 S3b)
-- requires: 20261222201947_github_mirror
-- requires: 20261222181539_github_hook_kind
--
-- The limit of the mirror until S3b (github-request-inventory.md section 4.1, amendment of 2026-12-23): a delivery is
-- authenticated by its hook's secret alone, so an owner who holds a hook's secret could send facts that name objects of
-- another owner, and the mirror took them like any other. From this migration on every row of the mirror is bound to
-- the GitHub owner whose hook spoke for the delivery that wrote it (`owner`, `agent_hub.ghmirror.store`): the owner the
-- webhook route stored with the delivery (`hub.github_delivery_raw.owner`), which it checked against the hook - an
-- `owner` hook speaks only for its own owner, an `app` hook's deliveries are signed by GitHub with the App's secret,
-- which no owner holds. The owner is part of each row's key: a delivery writes and reads only the rows of its own
-- owner, so a fact one owner's hook sends about another owner's object lands in a row of its own owner and never
-- touches the other's. A repository a hook names that another owner's row holds as well marks the older row
-- (`gh_sync_reason` cause `moved`): a transfer, or a hook that names a foreign object; either way that row is no longer
-- current, and a read decides (S3c).
--
-- The rows of S3a's five tables of the class `projection` are deleted and the projector's rebuild is requested
-- (`agent_hub.ghmirror.rebuild`): it replays the stored deliveries, which bind every row again by the same code, and the
-- comparison pauses until the replay ends. The append-only `gh_pull_event` keeps its rows; a row of before has no owner
-- and is read by no one, and the replay writes each event again under its owner (the unique index now holds the owner).
-- Each open reason takes the owner of the delivery that opened it; one whose delivery names no owner is closed by its
-- own delivery, with its running total.
-- S4's tables (`20261223164829_github_mirror_checks`) keep their rows and get no owner column here: their reasons are
-- bound to the delivery's owner like every other reason, their rows are not yet.
--
-- `gh_owner_map`: the mapping of a GitHub owner to a platform organization (plan section 4.5): an active admin of the
-- organization asks for it, a platform operator confirms it, and either ends it; one open request or mapping per owner.
-- It grants nothing yet: no route reads the mirror's facts before the packages that serve them (S7 to S12).

DELETE FROM hub.gh_a38_review;
DELETE FROM hub.gh_comment;
DELETE FROM hub.gh_label;
DELETE FROM hub.gh_pull;
DELETE FROM hub.gh_repo;

ALTER TABLE hub.gh_repo ADD COLUMN owner text NOT NULL CHECK (owner ~ '^[a-z0-9][a-z0-9-]{0,38}$');
ALTER TABLE hub.gh_repo DROP CONSTRAINT gh_repo_pkey, ADD PRIMARY KEY (id, owner);

ALTER TABLE hub.gh_pull ADD COLUMN owner text NOT NULL CHECK (owner ~ '^[a-z0-9][a-z0-9-]{0,38}$');
ALTER TABLE hub.gh_pull DROP CONSTRAINT gh_pull_pkey, ADD PRIMARY KEY (id, owner);
ALTER TABLE hub.gh_pull DROP CONSTRAINT gh_pull_repository_id_number_key, ADD UNIQUE (repository_id, number, owner);

ALTER TABLE hub.gh_label ADD COLUMN owner text NOT NULL CHECK (owner ~ '^[a-z0-9][a-z0-9-]{0,38}$');
ALTER TABLE hub.gh_label DROP CONSTRAINT gh_label_pkey, ADD PRIMARY KEY (id, owner);

ALTER TABLE hub.gh_comment ADD COLUMN owner text NOT NULL CHECK (owner ~ '^[a-z0-9][a-z0-9-]{0,38}$');
ALTER TABLE hub.gh_comment DROP CONSTRAINT gh_comment_pkey, ADD PRIMARY KEY (id, owner);

ALTER TABLE hub.gh_a38_review ADD COLUMN owner text NOT NULL CHECK (owner ~ '^[a-z0-9][a-z0-9-]{0,38}$');
ALTER TABLE hub.gh_a38_review DROP CONSTRAINT gh_a38_review_pkey, ADD PRIMARY KEY (id, owner);

-- null: an event written before this migration, which no reader reads
ALTER TABLE hub.gh_pull_event ADD COLUMN owner text CHECK (owner ~ '^[a-z0-9][a-z0-9-]{0,38}$');
DROP INDEX hub.gh_pull_event_once;
CREATE UNIQUE INDEX gh_pull_event_once ON hub.gh_pull_event (pull_id, owner, action, at, actor_id, detail)
  NULLS NOT DISTINCT;

-- null: a reason of a delivery that names no owner (kind `delivery`), or a closed reason of before this migration
ALTER TABLE hub.gh_sync_reason ADD COLUMN owner text CHECK (owner ~ '^[a-z0-9][a-z0-9-]{0,38}$');
ALTER TABLE hub.gh_sync_reason DROP CONSTRAINT gh_sync_reason_cause_check, ADD CONSTRAINT gh_sync_reason_cause_check
  CHECK (cause IN ('tie', 'field_missing', 'unreadable', 'failed', 'future', 'owner', 'moved'));
UPDATE hub.gh_sync_reason s SET owner = r.owner FROM hub.github_delivery_raw r
  WHERE r.seq = s.seq AND s.closed_at IS NULL;
WITH c AS (UPDATE hub.gh_sync_reason SET closed_at = now(), closed_seq = seq
  WHERE closed_at IS NULL AND owner IS NULL RETURNING kind, cause)
INSERT INTO hub.gh_total (figure, label, name, count) SELECT 'reason', kind, cause, -count(*) FROM c
  GROUP BY kind, cause ON CONFLICT (figure, label, name) DO UPDATE SET count = hub.gh_total.count + EXCLUDED.count;
DROP INDEX hub.gh_sync_reason_open;
CREATE INDEX gh_sync_reason_open ON hub.gh_sync_reason (kind, object_id, owner) INCLUDE (cause, seq)
  WHERE closed_at IS NULL;

-- the rebuild binds every row again (agent_hub.ghmirror.rebuild); nothing to replay when the projector never moved
UPDATE hub.gh_position SET rebuild_requested_at = now()
  WHERE name = 'projector' AND (seq > 0 OR replay_until IS NOT NULL OR clearing);

CREATE TABLE hub.gh_owner_map (
  id            uuid        PRIMARY KEY,
  owner         text        NOT NULL CHECK (owner ~ '^[a-z0-9][a-z0-9-]{0,38}$'),
  org_id        uuid        NOT NULL,
  requested_by  uuid        NOT NULL,
  requested_at  timestamptz NOT NULL,
  confirmed_by  uuid,
  confirmed_at  timestamptz,
  ended_by      uuid,
  ended_at      timestamptz,
  CHECK ((confirmed_by IS NULL) = (confirmed_at IS NULL)),
  CHECK ((ended_by IS NULL) = (ended_at IS NULL)),
  CHECK (confirmed_at IS NULL OR confirmed_at >= requested_at),
  CHECK (ended_at IS NULL OR ended_at >= requested_at)
);
-- one open request or mapping per GitHub owner, and the operator's list of them by owner
CREATE UNIQUE INDEX gh_owner_map_open ON hub.gh_owner_map (owner) WHERE ended_at IS NULL;
-- an organization's requests and mappings, newest first
CREATE INDEX gh_owner_map_org ON hub.gh_owner_map (org_id, requested_at DESC);

REVOKE ALL ON hub.gh_owner_map FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.gh_owner_map TO {writer};
CREATE TRIGGER gh_owner_map_history AFTER UPDATE OR DELETE ON hub.gh_owner_map
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
