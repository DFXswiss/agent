-- 20261212121117_repo_overview: The central repository overview: watched repositories, pull request versions, repository snapshots and changes (ADR-1035).
--
-- The hub keeps no repository name, pull request number, title, author or branch in the clear (04-crypto.md section 7):
-- the name of a watched repository and the body of a pull request are sealed under the workgroup key (section 4.11c);
-- the hub keeps the states the central executor decided beside an opaque tag and counts them.
--
-- The hub does not delete (E-66): removing a watched repository sets `removed_at`; a newer version of a pull request (`repo_item`) or
-- of a repository's snapshot marks the older one `superseded_at` and the older row stays; `repo_change` is append-only.
-- The grants hold no DELETE. Row IDs are UUIDv7 (time-ordered). Every row names its organization (`org_id`, the
-- export of an organization selects by it). IDs of organizations, workgroups, users and devices are
-- plain IDs without a foreign key, so no deletion elsewhere ever deletes a row of the overview or is blocked by one.

CREATE TABLE hub.repo_watch (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  wg_id       uuid        NOT NULL,
  epoch       integer     NOT NULL CHECK (epoch >= 1),
  sealed      text        NOT NULL,
  added_by    uuid        NOT NULL,
  added_at    timestamptz NOT NULL,
  removed_by  uuid,
  removed_at  timestamptz,
  read_at     timestamptz,
  read_error  text,
  read_by     uuid,
  CHECK ((removed_at IS NULL) = (removed_by IS NULL))
);

CREATE INDEX repo_watch_org ON hub.repo_watch (org_id, added_at, id) WHERE removed_at IS NULL;

CREATE TABLE hub.repo_snapshot (
  id             uuid        PRIMARY KEY,
  org_id         uuid        NOT NULL,
  watch_id       uuid        NOT NULL REFERENCES hub.repo_watch (id),
  at             timestamptz NOT NULL,
  private        boolean     NOT NULL,
  open_issues    integer     NOT NULL CHECK (open_issues >= 0),
  ci_develop     text        CHECK (ci_develop IN ('success', 'failure', 'pending', 'none')),
  ci_staging     text        CHECK (ci_staging IN ('success', 'failure', 'pending', 'none')),
  ci_main        text        CHECK (ci_main IN ('success', 'failure', 'pending', 'none')),
  superseded_at  timestamptz
);

CREATE UNIQUE INDEX repo_snapshot_current ON hub.repo_snapshot (watch_id) WHERE superseded_at IS NULL;

CREATE TABLE hub.repo_item (
  id             uuid        PRIMARY KEY,
  org_id         uuid        NOT NULL,
  watch_id       uuid        NOT NULL REFERENCES hub.repo_watch (id),
  tag            text        NOT NULL,
  at             timestamptz NOT NULL,
  state          text        NOT NULL CHECK (state IN ('open', 'merged', 'closed')),
  class          text        NOT NULL
                 CHECK (class IN ('release', 'superseded', 'draft', 'conflict', 'red', 'ready', 'waiting')),
  draft          boolean     NOT NULL,
  release        boolean     NOT NULL,
  counted        boolean     NOT NULL,
  ci             text        NOT NULL CHECK (ci IN ('success', 'failure', 'pending', 'none')),
  mergeable      text        NOT NULL CHECK (mergeable IN ('clean', 'conflict', 'unknown')),
  review         text        NOT NULL CHECK (review IN ('approved', 'changes_requested', 'review_required', 'none')),
  epoch          integer     NOT NULL CHECK (epoch >= 1),
  sealed         text        NOT NULL,
  fp             text        NOT NULL,
  links          jsonb       NOT NULL,
  superseded_at  timestamptz
);

CREATE UNIQUE INDEX repo_item_current ON hub.repo_item (watch_id, tag) WHERE superseded_at IS NULL;
CREATE INDEX repo_item_open ON hub.repo_item (watch_id) WHERE superseded_at IS NULL AND state = 'open';

CREATE TABLE hub.repo_change (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  watch_id    uuid        NOT NULL REFERENCES hub.repo_watch (id),
  at          timestamptz NOT NULL,
  kind        text        NOT NULL CHECK (kind IN ('opened', 'merged', 'closed', 'class', 'branch')),
  tag         text,
  item_id     uuid        REFERENCES hub.repo_item (id),
  ref         text        CHECK (ref IN ('develop', 'staging', 'main')),
  from_value  text,
  to_value    text,
  CHECK ((kind = 'branch') = (ref IS NOT NULL)),
  CHECK ((kind = 'branch') = (tag IS NULL))
);

CREATE INDEX repo_change_at ON hub.repo_change (watch_id, at, id);

REVOKE ALL ON hub.repo_watch, hub.repo_snapshot, hub.repo_item, hub.repo_change FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.repo_watch, hub.repo_snapshot, hub.repo_item TO {writer};
GRANT SELECT, INSERT ON hub.repo_change TO {writer};
