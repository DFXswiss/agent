-- 20261230120622_covered_pulls: The pull requests of every repository of a GitHub owner whose webhook posts to the hub, beside the core repositories (ADR-4518)
-- requires: 20261229140500_pull_figures
-- requires: 20261222193000_pr_link_pull
--
-- The page Pull Requests and `agent-platform pr list --org` show the open pull requests of every repository of every
-- GitHub owner with an active owner webhook. The core repositories (`hub.core_repo`, `hub.core_pull`) and their reader
-- stay as they are. Every other such repository keeps its state in the tables below, which only a display reads: no
-- merge, Ready, review, release, CI start or measurement takes a row of them, and none of them references a table of
-- the core repositories.
--
-- `covered_repo`: one row per repository of a covered owner and organization (`agent_hub.pulls.covered.repos`), by the
-- job `pulls.covered_repos`. `state`: `covered` (read by `pulls.covered_read`), `archived` (GitHub's word, not read),
-- `not_installed` (a delivery named it and no installation reaches it), `forbidden` (GitHub refused the read) or
-- `retired` (it became a core repository, or its owner has no active webhook any more). `read_at`: the newest read
-- GitHub answered; `read_error` and `read_failure`: why the newest one failed, null after an answer; `reconciled_at`:
-- the start of the newest complete reading of its open pull requests; `interval_seconds` and `due_at`: its lane and the
-- time of its next reconciliation; `first_seen_at`: when the hub first knew it.
--
-- `covered_pull`: one row per pull request the hub saw open in such a repository, with the columns of `hub.core_pull`
-- the page reads under the same names, so both are read with one column order (`agent_hub.pulls.shown.FACTS`,
-- `agent_hub.pulls.covered.store.FACTS`). `rollup` and `comments` are GitHub's words at the newest full read, which the
-- reconciliation compares. `read_at` is null until the first full read, `asked_at` the time the hub last asked GitHub for
-- it in full, `due_at` when it does so next, null while nothing asks for it. `responsible_task` is display only: no row
-- of `hub.core_pull_task` is written.
--
-- `covered_pull_shown`: `hub.core_pull_shown` for these pull requests, column for column.
--
-- `covered_cursor`: per organization the last stored delivery (`hub.github_delivery_raw.seq`) whose repository name the
-- job took over.
--
-- `core_pull_open_window.coverage`: the points of the chart at which the number of counted repositories changed, a list
-- of `{slot, repos}`; null for a row of the hub before.
--
-- The hub deletes no row (E-66): the grants hold no DELETE, and `hub.keep_row()` keeps every overwritten row of
-- `covered_repo` and `covered_pull`; a change of the bump columns alone keeps none. No text of a comment or review and no
-- code is stored (E-67). The previous hub code runs on this schema unchanged.

CREATE TABLE hub.covered_repo (
  id               uuid        PRIMARY KEY,
  org_id           uuid        NOT NULL,
  full_name        text        NOT NULL
                   CHECK (full_name = lower(full_name) AND full_name ~ '^[a-z0-9][a-z0-9-]{0,38}/[a-z0-9._-]{1,100}$'),
  github_id        bigint      CHECK (github_id > 0),
  private          boolean,
  archived         boolean     NOT NULL DEFAULT false,
  default_branch   text        CHECK (octet_length(default_branch) BETWEEN 1 AND 255),
  state            text        NOT NULL CHECK (state IN ('covered', 'archived', 'not_installed', 'forbidden', 'retired')),
  read_at          timestamptz,
  read_error       text        CHECK (read_error IN ('not_installed', 'forbidden')),
  read_failure     text        CHECK (read_failure IN ('unauthorized', 'forbidden', 'not_found', 'rate_limited',
                                 'unavailable', 'timeout', 'unreachable', 'invalid_answer', 'refused')),
  reconciled_at    timestamptz,
  interval_seconds integer     NOT NULL DEFAULT 1800 CHECK (interval_seconds IN (60, 300, 1800)),
  due_at           timestamptz NOT NULL,
  first_seen_at    timestamptz NOT NULL,
  CONSTRAINT covered_repo_name UNIQUE (org_id, full_name)
);

CREATE TABLE hub.covered_pull (
  id                uuid        PRIMARY KEY,
  org_id            uuid        NOT NULL,
  repo_id           uuid        NOT NULL REFERENCES hub.covered_repo (id),
  number            integer     NOT NULL CHECK (number > 0),
  title             text        NOT NULL CHECK (char_length(title) <= 300),
  author            text        NOT NULL CHECK (octet_length(author) BETWEEN 1 AND 100),
  draft             boolean     NOT NULL,
  labels            text[]      NOT NULL DEFAULT '{}',
  state             text        NOT NULL CHECK (state IN ('open', 'merged', 'closed')),
  base              text        NOT NULL CHECK (octet_length(base) BETWEEN 1 AND 255),
  head              text        NOT NULL CHECK (octet_length(head) BETWEEN 1 AND 255),
  head_sha          text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  created_at        timestamptz NOT NULL,
  updated_at        timestamptz NOT NULL,
  merged_at         timestamptz,
  closed_at         timestamptz,
  mergeable         text        CHECK (mergeable IN ('clean', 'conflict')),
  mergeable_current boolean     NOT NULL DEFAULT false,
  ci                text        NOT NULL DEFAULT 'none' CHECK (ci IN ('success', 'failure', 'pending', 'none')),
  rollup            text        CHECK (rollup ~ '^[A-Z_]{1,32}$'),
  comments          integer     NOT NULL DEFAULT 0 CHECK (comments >= 0),
  review1_result    text        CHECK (review1_result IN ('no_defect', 'defects', 'invalid')),
  review1_head_sha  text        CHECK (review1_head_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  review1_on_head   boolean     NOT NULL DEFAULT false,
  review2_result    text        CHECK (review2_result IN ('no_defect', 'defects', 'invalid')),
  review2_head_sha  text        CHECK (review2_head_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  review2_on_head   boolean     NOT NULL DEFAULT false,
  merge_ready       boolean     NOT NULL DEFAULT false,
  release           boolean     NOT NULL DEFAULT false,
  responsible_task  uuid,
  changed_at        timestamptz NOT NULL,
  read_at           timestamptz,
  asked_at          timestamptz,
  due_at            timestamptz,
  CONSTRAINT covered_pull_number UNIQUE (repo_id, number)
);
CREATE INDEX covered_pull_open ON hub.covered_pull (repo_id, number) WHERE state = 'open';
CREATE INDEX covered_pull_due ON hub.covered_pull (org_id, due_at, id) WHERE state = 'open' AND due_at IS NOT NULL;
CREATE INDEX covered_pull_head_sha ON hub.covered_pull (repo_id, head_sha) WHERE state = 'open';

CREATE TABLE hub.covered_pull_shown (
  pull_id    uuid        PRIMARY KEY REFERENCES hub.covered_pull (id),
  org_id     uuid        NOT NULL,
  repo_id    uuid        NOT NULL,
  number     integer     NOT NULL,
  counted    boolean     NOT NULL,
  state      text        NOT NULL,
  rank       smallint    NOT NULL,
  blockers   text[]      NOT NULL,
  next       text        NOT NULL,
  age_hours  smallint    NOT NULL CHECK (age_hours >= 0),
  release    boolean     NOT NULL,
  task_id    uuid,
  wg_id      uuid,
  person_id  uuid,
  created_at timestamptz NOT NULL,
  changed_at timestamptz NOT NULL,
  wgs        uuid[]      NOT NULL,
  work       jsonb       NOT NULL,
  outside    jsonb       NOT NULL,
  stored_at  timestamptz NOT NULL,
  CHECK ((task_id IS NULL) = (wg_id IS NULL) AND (task_id IS NULL) = (person_id IS NULL))
);
CREATE INDEX covered_pull_shown_counted ON hub.covered_pull_shown (org_id, created_at DESC, pull_id DESC) WHERE counted;

CREATE TABLE hub.covered_cursor (
  org_id uuid   PRIMARY KEY,
  seq    bigint NOT NULL CHECK (seq >= 0)
);

ALTER TABLE hub.core_pull_open_window
  ADD COLUMN coverage jsonb CONSTRAINT core_pull_open_window_coverage CHECK (jsonb_typeof(coverage) = 'array');

REVOKE ALL ON hub.covered_repo, hub.covered_pull, hub.covered_pull_shown, hub.covered_cursor FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.covered_repo, hub.covered_pull, hub.covered_pull_shown, hub.covered_cursor
  TO {writer};

CREATE TRIGGER covered_repo_history AFTER UPDATE OR DELETE ON hub.covered_repo
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '',
    'read_at,reconciled_at,interval_seconds,due_at');
CREATE TRIGGER covered_pull_history AFTER UPDATE OR DELETE ON hub.covered_pull
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '',
    'responsible_task,changed_at,read_at,asked_at,due_at');
