-- 20261214093443_repo_ignore: The pull requests a person ignores in the repository overview (ADR-1035 amendment).
-- requires: 20261212121117_repo_overview
--
-- A row names a pull request of a watched repository by its entry and opaque tag (ADR-1035 section 5: the tag of a pull
-- request stays the same for the entry's life), never by its number. The overview leaves the person's active rows out
-- of that person's pull requests and counts (`agent_hub.repos.store.overview`).
--
-- The hub does not delete (E-66): removing a row sets `removed_at` and `removed_by`; ignoring the same pull request again
-- adds a new row. The grants hold no DELETE. Row IDs are UUIDv7 (time-ordered). Every row names its organization (the
-- export of an organization selects by it); IDs of organizations and users are plain IDs without a foreign key.

CREATE TABLE hub.repo_ignore (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  user_id     uuid        NOT NULL,
  watch_id    uuid        NOT NULL REFERENCES hub.repo_watch (id),
  tag         text        NOT NULL,
  created_at  timestamptz NOT NULL,
  removed_at  timestamptz,
  removed_by  uuid,
  CHECK ((removed_at IS NULL) = (removed_by IS NULL))
);

CREATE UNIQUE INDEX repo_ignore_user ON hub.repo_ignore (user_id, watch_id, tag) WHERE removed_at IS NULL;

REVOKE ALL ON hub.repo_ignore FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.repo_ignore TO {writer};
