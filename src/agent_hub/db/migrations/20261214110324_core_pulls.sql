-- 20261214110324_core_pulls: The pull requests of the core repositories, kept by the hub itself (ADR-1137 section 4).
-- requires: 20261212095639_row_history_bumps
--
-- The hub reads the pull requests of the core repositories of `docs/a38.md` itself and keeps their current state in
-- the clear (ADR-1137 sections 4 and 8): repository names, numbers, titles, authors, branches, SHAs, states, times,
-- check names and states, review results, the newest comment's author and time, the task link. Not kept (E-67): the
-- body of a pull request, the texts of comments and reviews, diffs, file contents and the logs of check runs.
--
-- The hub does not delete (E-66): the grants hold no DELETE. Every overwritten row of `core_repo`, `core_branch`,
-- `core_pull`, `core_check` and `core_review` is copied by `hub.keep_row()` (`agent_hub.storage.history`); a re-read
-- that changes nothing but the read time and its source keeps no version (bump columns). `core_pull_change` and
-- `core_pull_task` are append-only. A repository removed from the list gets `unlisted_at` and keeps its rows, a branch
-- removed from a repository's row likewise. Row IDs are UUIDv7. Every row names its organization (`org_id`, the export
-- of an organization selects by it); organization, task, session and operation IDs are plain IDs without a foreign key,
-- so no deletion elsewhere removes a row or is blocked by one.

CREATE TABLE hub.core_repo (
  id              uuid        PRIMARY KEY,
  org_id          uuid        NOT NULL,
  full_name       text        CHECK (full_name = lower(full_name) AND full_name ~ '^[a-z0-9][a-z0-9-]{{0,38}}/[a-z0-9._-]{{1,100}}$'),
  alias           text        CHECK (alias ~ '^[a-z][a-z0-9_-]{{0,31}}$'),
  github_id       bigint      CHECK (github_id > 0),
  private         boolean,
  default_branch  text        CHECK (octet_length(default_branch) BETWEEN 1 AND 255),
  listed_at       timestamptz NOT NULL,
  unlisted_at     timestamptz,
  read_at         timestamptz,
  read_error      text        CHECK (read_error IN ('alias_unmapped', 'not_installed', 'forbidden')),
  open_issues     integer     CHECK (open_issues >= 0),
  -- the reader's state of section 2 with its details, so every answer shows what the database holds: `ok` with its
  -- reconciliation interval (60 s, or 300 s while the bucket runs low), `throttled` with the time GitHub resets the
  -- bucket, `not_configured` with neither; a repository the reader cannot read carries `read_error` instead
  reader             text        NOT NULL DEFAULT 'not_configured' CHECK (reader IN ('ok', 'throttled', 'not_configured')),
  reader_reset_at    timestamptz,
  reconcile_seconds  integer     CHECK (reconcile_seconds IN (60, 300)),
  CHECK ((reader = 'throttled') = (reader_reset_at IS NOT NULL)),
  CHECK ((reader = 'ok') = (reconcile_seconds IS NOT NULL)),
  CHECK (full_name IS NOT NULL OR alias IS NOT NULL),
  CHECK ((read_error IS NOT DISTINCT FROM 'alias_unmapped') = (full_name IS NULL))
);

-- one listed row per repository and per alias of an organization; an unlisted row stays beside a new one
CREATE UNIQUE INDEX core_repo_listed_name ON hub.core_repo (org_id, full_name)
  WHERE unlisted_at IS NULL AND full_name IS NOT NULL;
CREATE UNIQUE INDEX core_repo_listed_alias ON hub.core_repo (org_id, alias) WHERE unlisted_at IS NULL AND alias IS NOT NULL;
CREATE INDEX core_repo_org ON hub.core_repo (org_id, listed_at, id);

CREATE TABLE hub.core_branch (
  id           uuid        PRIMARY KEY,
  org_id       uuid        NOT NULL,
  repo_id      uuid        NOT NULL REFERENCES hub.core_repo (id),
  name         text        NOT NULL CHECK (octet_length(name) BETWEEN 1 AND 255),
  listed_at    timestamptz NOT NULL,
  unlisted_at  timestamptz,
  head_sha     text        CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  ci           text        NOT NULL DEFAULT 'none' CHECK (ci IN ('success', 'failure', 'pending', 'none')),
  ci_counts    jsonb       NOT NULL DEFAULT '{{}}' CHECK (jsonb_typeof(ci_counts) = 'object'),
  read_at      timestamptz,
  UNIQUE (repo_id, name)
);

CREATE TABLE hub.core_pull (
  id                       uuid        PRIMARY KEY,
  org_id                   uuid        NOT NULL,
  repo_id                  uuid        NOT NULL REFERENCES hub.core_repo (id),
  number                   integer     NOT NULL CHECK (number > 0),
  -- GitHub's facts
  title                    text        NOT NULL CHECK (char_length(title) <= 300),
  author                   text        NOT NULL CHECK (octet_length(author) BETWEEN 1 AND 100),
  draft                    boolean     NOT NULL,
  labels                   text[]      NOT NULL DEFAULT '{{}}',
  state                    text        NOT NULL CHECK (state IN ('open', 'merged', 'closed')),
  base                     text        NOT NULL CHECK (octet_length(base) BETWEEN 1 AND 255),
  head                     text        NOT NULL CHECK (octet_length(head) BETWEEN 1 AND 255),
  head_sha                 text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  merged_by                text        CHECK (octet_length(merged_by) BETWEEN 1 AND 100),
  created_at               timestamptz NOT NULL,
  updated_at               timestamptz NOT NULL,
  merged_at                timestamptz,
  closed_at                timestamptz,
  -- GitHub's `reviewDecision`, for display only: no rule and no class reads it (section 5)
  review_decision          text        CHECK (review_decision IN ('APPROVED', 'CHANGES_REQUESTED', 'REVIEW_REQUIRED')),
  -- the merge state (section 3): never GitHub's UNKNOWN; the last known answer with the head and base SHA it was
  -- computed for (`mergeable_for`), whether those are the current ones, and since when GitHub computes a new one
  mergeable                text        CHECK (mergeable IN ('clean', 'conflict')),
  mergeable_head_sha       text        CHECK (mergeable_head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  mergeable_base_sha       text        CHECK (mergeable_base_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  mergeable_current        boolean     NOT NULL DEFAULT false,
  mergeable_pending_since  timestamptz,
  -- the CI of the head
  ci                       text        NOT NULL DEFAULT 'none' CHECK (ci IN ('success', 'failure', 'pending', 'none')),
  ci_counts                jsonb       NOT NULL DEFAULT '{{}}' CHECK (jsonb_typeof(ci_counts) = 'object'),
  -- the review state (section 5)
  review1_count            integer     NOT NULL DEFAULT 0 CHECK (review1_count >= 0),
  review1_result           text        CHECK (review1_result IN ('no_defect', 'defects', 'invalid')),
  review1_head_sha         text        CHECK (review1_head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  review1_on_head          boolean     NOT NULL DEFAULT false,
  review2_count            integer     NOT NULL DEFAULT 0 CHECK (review2_count >= 0),
  review2_result           text        CHECK (review2_result IN ('no_defect', 'defects', 'invalid')),
  review2_head_sha         text        CHECK (review2_head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  review2_on_head          boolean     NOT NULL DEFAULT false,
  -- the comments: their count and the newest one's ID, author and time
  comments                 integer     NOT NULL DEFAULT 0 CHECK (comments >= 0),
  comment_id               bigint      CHECK (comment_id > 0),
  comment_author           text        CHECK (octet_length(comment_author) BETWEEN 1 AND 100),
  comment_at               timestamptz,
  -- computed at write time (section 5): the class of ADR-1035 section 6 with `merge_ready` for its class 6,
  -- `counted`, `merge_ready`, `release`
  class                    text        NOT NULL
                           CHECK (class IN ('release', 'superseded', 'draft', 'conflict', 'red', 'merge_ready', 'waiting')),
  counted                  boolean     NOT NULL,
  merge_ready              boolean     NOT NULL,
  release                  boolean     NOT NULL,
  -- when and by what the row was written: a delivery (its `github_delivery.seq`), a read on an event or the
  -- reconciliation
  read_at                  timestamptz NOT NULL,
  written_by               text        NOT NULL CHECK (written_by IN ('delivery', 'read', 'reconcile')),
  delivery_seq             bigint      CHECK (delivery_seq > 0),
  CHECK ((written_by = 'delivery') = (delivery_seq IS NOT NULL)),
  UNIQUE (repo_id, number)
);

-- the reads of section 7: the open pull requests of a repository by class, and the pull requests of a head commit
CREATE INDEX core_pull_open_class ON hub.core_pull (repo_id, class) WHERE state = 'open';
CREATE INDEX core_pull_head_sha ON hub.core_pull (head_sha);

CREATE TABLE hub.core_check (
  id            uuid        PRIMARY KEY,
  org_id        uuid        NOT NULL,
  repo_id       uuid        NOT NULL REFERENCES hub.core_repo (id),
  head_sha      text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  kind          text        NOT NULL CHECK (kind IN ('check_suite', 'check_run', 'status')),
  -- the workflow of a check suite or run; '' for a commit status and one without a workflow
  workflow      text        NOT NULL DEFAULT '' CHECK (octet_length(workflow) <= 1024),
  -- the suite's app or workflow name, the run's name, the status's context
  name          text        NOT NULL CHECK (octet_length(name) BETWEEN 1 AND 1024),
  status        text        NOT NULL CHECK (status ~ '^[a-z_]{{1,32}}$'),
  conclusion    text        CHECK (conclusion ~ '^[a-z_]{{1,32}}$'),
  github_id     bigint      NOT NULL CHECK (github_id > 0),
  started_at    timestamptz,
  completed_at  timestamptz,
  updated_at    timestamptz,
  heavy         boolean     NOT NULL DEFAULT false,
  read_at       timestamptz NOT NULL,
  UNIQUE (repo_id, head_sha, kind, workflow, name)
);

CREATE TABLE hub.core_review (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  repo_id     uuid        NOT NULL REFERENCES hub.core_repo (id),
  number      integer     NOT NULL CHECK (number > 0),
  comment_id  bigint      NOT NULL CHECK (comment_id > 0),
  run         smallint    NOT NULL CHECK (run IN (1, 2)),
  head_sha    text        CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  result      text        NOT NULL CHECK (result IN ('no_defect', 'defects', 'invalid')),
  -- the number of defects the record reports; none for an `invalid` record
  defects     integer     CHECK (defects >= 0),
  author      text        NOT NULL CHECK (octet_length(author) BETWEEN 1 AND 100),
  at          timestamptz NOT NULL,
  read_at     timestamptz NOT NULL,
  CHECK ((result = 'invalid') = (defects IS NULL)),
  CHECK ((result = 'defects') = (defects > 0)),
  UNIQUE (repo_id, comment_id)
);

CREATE INDEX core_review_number ON hub.core_review (repo_id, number, at);

CREATE TABLE hub.core_pull_change (
  id            uuid        PRIMARY KEY,
  org_id        uuid        NOT NULL,
  repo_id       uuid        NOT NULL REFERENCES hub.core_repo (id),
  number        integer     NOT NULL CHECK (number > 0),
  at            timestamptz NOT NULL,
  kind          text        NOT NULL CHECK (kind IN ('opened', 'merged', 'closed', 'reopened', 'head', 'draft', 'mergeable',
                                                    'ci', 'review', 'class', 'comment', 'task')),
  from_value    text        CHECK (octet_length(from_value) <= 1024),
  to_value      text        CHECK (octet_length(to_value) <= 1024),
  cause         text        NOT NULL CHECK (cause IN ('delivery', 'read', 'reconcile')),
  delivery_seq  bigint      CHECK (delivery_seq > 0),
  CHECK ((cause = 'delivery') = (delivery_seq IS NOT NULL))
);

-- the change feed of section 7, read by time
CREATE INDEX core_pull_change_at ON hub.core_pull_change (at, id);

CREATE TABLE hub.core_pull_task (
  id            uuid        PRIMARY KEY,
  org_id        uuid        NOT NULL,
  repo_id       uuid        NOT NULL REFERENCES hub.core_repo (id),
  number        integer     NOT NULL CHECK (number > 0),
  task_id       uuid        NOT NULL,
  session_id    uuid,
  operation_id  uuid,
  -- the roles of `hub.pr_involvement` (ADR-650) for a link of a device's involvement; none for a link by the title
  role          text        CHECK (role IN ('created', 'adopted', 'pushed', 'rebased', 'resolved_conflicts', 'commented',
                                            'reviewed', 'updated', 'merged', 'read', 'asked')),
  source        text        NOT NULL CHECK (source IN ('operation', 'title')),
  at            timestamptz NOT NULL,
  CHECK ((source = 'operation') = (role IS NOT NULL)),
  CHECK ((source = 'operation') = (operation_id IS NOT NULL))
);

-- the responsible task of a pull request: its newest link
CREATE INDEX core_pull_task_pull ON hub.core_pull_task (repo_id, number, at DESC);

REVOKE ALL ON hub.core_repo, hub.core_branch, hub.core_pull, hub.core_check, hub.core_review, hub.core_pull_change,
  hub.core_pull_task FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_repo, hub.core_branch, hub.core_pull, hub.core_check, hub.core_review
  TO {writer};
GRANT SELECT, INSERT ON hub.core_pull_change, hub.core_pull_task TO {writer};

CREATE TRIGGER core_repo_history AFTER UPDATE OR DELETE ON hub.core_repo
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '', 'read_at');
CREATE TRIGGER core_branch_history AFTER UPDATE OR DELETE ON hub.core_branch
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '', 'read_at');
CREATE TRIGGER core_pull_history AFTER UPDATE OR DELETE ON hub.core_pull
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '', 'read_at,written_by,delivery_seq');
CREATE TRIGGER core_check_history AFTER UPDATE OR DELETE ON hub.core_check
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '', 'read_at');
CREATE TRIGGER core_review_history AFTER UPDATE OR DELETE ON hub.core_review
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '', 'read_at');

CREATE TRIGGER core_pull_change_no_change BEFORE UPDATE OR DELETE ON hub.core_pull_change
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER core_pull_change_no_truncate BEFORE TRUNCATE ON hub.core_pull_change
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.core_pull_change ENABLE ALWAYS TRIGGER core_pull_change_no_change;
ALTER TABLE hub.core_pull_change ENABLE ALWAYS TRIGGER core_pull_change_no_truncate;
CREATE TRIGGER core_pull_task_no_change BEFORE UPDATE OR DELETE ON hub.core_pull_task
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER core_pull_task_no_truncate BEFORE TRUNCATE ON hub.core_pull_task
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.core_pull_task ENABLE ALWAYS TRIGGER core_pull_task_no_change;
ALTER TABLE hub.core_pull_task ENABLE ALWAYS TRIGGER core_pull_task_no_truncate;
