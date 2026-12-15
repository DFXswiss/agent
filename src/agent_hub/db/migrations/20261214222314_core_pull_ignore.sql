-- 20261214222314_core_pull_ignore: The pull requests of the core repositories a person ignores (ADR-1035 amendment 1, ADR-1137).
-- requires: 20261214110324_core_pulls
--
-- A row names a pull request of a core repository by its row in `hub.core_pull` (ADR-1137 "Coordination with open pull
-- requests", #1117): the hub keeps that row in the clear, so the ignore list needs no tag the client computed. The
-- reads of `agent_hub.pulls.read` leave a person's active rows out of that person's answer (`ignored=0`, the default)
-- or list only them (`ignored=1`).
--
-- The hub does not delete (E-66): removing a row sets `removed_at` and `removed_by`; ignoring the same pull request
-- again adds a new row. The grants hold no DELETE. Row IDs are UUIDv7 (time-ordered). Every row names its organization
-- (the export of an organization selects by it); IDs of organizations and users are plain IDs without a foreign key.

CREATE TABLE hub.core_pull_ignore (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  user_id     uuid        NOT NULL,
  core_pull_id uuid       NOT NULL REFERENCES hub.core_pull (id),
  created_at  timestamptz NOT NULL,
  removed_at  timestamptz,
  removed_by  uuid,
  CHECK ((removed_at IS NULL) = (removed_by IS NULL))
);

CREATE UNIQUE INDEX core_pull_ignore_user ON hub.core_pull_ignore (user_id, core_pull_id) WHERE removed_at IS NULL;

-- The change feed of only the ignored pull requests (`ignored=1`) starts from the caller's at most 500 rows and reads
-- each pull request's changes in the feed's order (`agent_hub.pulls.read.IGNORED_CHANGES`); without this index it
-- walked every change of the organization.
CREATE INDEX core_pull_change_pull ON hub.core_pull_change (repo_id, number, at, id);

REVOKE ALL ON hub.core_pull_ignore FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_pull_ignore TO {writer};
