-- 20261222201947_github_mirror: the mirror of GitHub's pull request facts projected from the stored deliveries (ADR-2032 S3a)
-- requires: 20261221213000_github_delivery_raw
--
-- The first part of work package S3 of ADR-2032 (`agent_hub.ghmirror`, docs/platform/github-request-inventory.md
-- sections 4.1 and 4.2). The job `ghmirror.project` reads `hub.github_delivery_raw` in the order of `seq` from its own
-- position and writes the facts of repositories, pull requests, pull request events, labels, issue comments and the
-- A38 review records of comments; the job `ghmirror.compare` compares them with `hub.core_pull` and `hub.core_review`
-- and counts each difference by cause. Both run only while the switch `github_mirror` is on (`src/agent_hub/features.json`);
-- nothing reads the mirror yet.
--
-- Every fact row is keyed by GitHub's own identifier, never by a name, and carries `seq` (the stored delivery that
-- wrote it; null for a row of the import or a read, which S3c adds), `as_of` (GitHub's time of the fact), `written_at`
-- and `source`. `fact_digest` is the SHA-256 of the projected facts without these four: a second copy of the same fact
-- (the same change over a second hook) has the same digest and writes nothing, and two facts of one object with the
-- same `as_of` and different digests are a tie, kept as the larger digest with a reason in `gh_sync_reason`.
-- No text is a column: a row of a pull request or a comment keeps `text_seq`, the delivery that holds its newest text,
-- and `text_digest`, the SHA-256 of that text; what the hub derives from a text at projection is kept (the A38 review
-- record of a comment, the declared auto-merge class of a pull request text).
--
-- The fact tables are a projection of the append-only `hub.github_delivery_raw` (`agent_hub.storage.history` class
-- `projection`, rebuilt by the projector itself, `agent_hub.ghmirror.rebuild`, with each row's `written_at` the
-- `received_at` of its delivery): an overwritten fact is rebuilt from the delivery its row named in `seq`, so no trigger copies it into
-- `hub.row_history`, whose selection would put one owner's facts into every organization's export (kind `hub`).
-- `gh_sync_reason` is appended and closed once; `gh_count` only adds; `gh_position` holds the positions;
-- `gh_compare` is the current result of the comparison, its changes counted in `gh_count`; `gh_total` keeps the
-- running totals of these three that the figures read (bounded rows, moved with them). The scope of the import
-- (`gh_table_scope`) comes with the import that writes it (S3c), the owner mapping of section 4.5 with the route of an
-- organization's administrator that creates it (S3b).
--
-- The hub's previous code never reads these tables; this migration changes no existing table.

CREATE TABLE hub.gh_repo (
  id            bigint      PRIMARY KEY CHECK (id > 0),
  owner_id      bigint      NOT NULL CHECK (owner_id > 0),
  owner_login   text        NOT NULL CHECK (owner_login ~ '^[a-z0-9][a-z0-9-]{0,38}$'),
  full_name     text        NOT NULL CHECK (full_name ~ '^[a-z0-9][a-z0-9-]{0,38}/[a-z0-9._-]{1,100}$'),
  private       boolean     NOT NULL,
  fork          boolean     NOT NULL,
  archived      boolean     NOT NULL,
  default_ref   text        CHECK (octet_length(default_ref) BETWEEN 1 AND 255),
  deleted       boolean     NOT NULL DEFAULT false,
  fact_digest   bytea       NOT NULL CHECK (octet_length(fact_digest) = 32),
  seq           bigint      CHECK (seq > 0),
  as_of         timestamptz NOT NULL,
  written_at    timestamptz NOT NULL,
  source        text        NOT NULL CHECK (source IN ('delivery', 'import', 'read')),
  CHECK ((source = 'delivery') = (seq IS NOT NULL))
);
CREATE INDEX gh_repo_full_name ON hub.gh_repo (full_name, as_of DESC);
CREATE INDEX gh_repo_owner ON hub.gh_repo (owner_id);

CREATE TABLE hub.gh_pull (
  id                  bigint      PRIMARY KEY CHECK (id > 0),
  repository_id       bigint      NOT NULL CHECK (repository_id > 0),
  number              integer     NOT NULL CHECK (number > 0),
  state               text        NOT NULL CHECK (state IN ('open', 'closed')),
  merged              boolean     NOT NULL,
  draft               boolean     NOT NULL,
  author_id           bigint      CHECK (author_id > 0),
  author_login        text        CHECK (octet_length(author_login) BETWEEN 1 AND 100),
  head_ref            text        NOT NULL CHECK (octet_length(head_ref) BETWEEN 1 AND 255),
  head_sha            text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  head_repository_id  bigint      CHECK (head_repository_id > 0),
  base_ref            text        NOT NULL CHECK (octet_length(base_ref) BETWEEN 1 AND 255),
  base_sha            text        NOT NULL CHECK (base_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  label_ids           bigint[]    NOT NULL,
  labels              text[]      NOT NULL,
  created_at          timestamptz NOT NULL,
  closed_at           timestamptz,
  merged_at           timestamptz,
  merged_by           text        CHECK (octet_length(merged_by) BETWEEN 1 AND 100),
  merge_sha           text        CHECK (merge_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  auto_merge          boolean     NOT NULL,
  -- the auto-merge class the text declares (`agent_hub.automerge.declared.declaration`): a class, `class_declaration`
  -- for a declaration out of form, null for none; the switches of `feature_off`
  declared_class      text        CHECK (declared_class IN ('bugfix', 'feature_off', 'tests', 'class_declaration')),
  declared_switches   text[]      NOT NULL,
  text_seq            bigint      CHECK (text_seq > 0),
  text_digest         bytea       NOT NULL CHECK (octet_length(text_digest) = 32),
  fact_digest         bytea       NOT NULL CHECK (octet_length(fact_digest) = 32),
  seq                 bigint      CHECK (seq > 0),
  as_of               timestamptz NOT NULL,
  written_at          timestamptz NOT NULL,
  source              text        NOT NULL CHECK (source IN ('delivery', 'import', 'read')),
  CHECK ((source = 'delivery') = (seq IS NOT NULL)),
  UNIQUE (repository_id, number)
);
CREATE INDEX gh_pull_head_sha ON hub.gh_pull (head_sha);

CREATE TABLE hub.gh_pull_event (
  id             uuid        PRIMARY KEY,
  pull_id        bigint      NOT NULL CHECK (pull_id > 0),
  repository_id  bigint      NOT NULL CHECK (repository_id > 0),
  number         integer     NOT NULL CHECK (number > 0),
  action         text        NOT NULL CHECK (action ~ '^[a-z][a-z0-9_]{0,63}$'),
  at             timestamptz NOT NULL,
  actor_id       bigint      CHECK (actor_id > 0),
  actor_login    text        CHECK (octet_length(actor_login) BETWEEN 1 AND 100),
  -- what the action names: the label of `labeled` and `unlabeled`, the reviewer of a review request, the new head
  -- of `synchronize`, the previous base of `edited`; null for an action that names nothing
  detail         text        CHECK (octet_length(detail) BETWEEN 1 AND 255),
  seq            bigint      CHECK (seq > 0),
  written_at     timestamptz NOT NULL,
  source         text        NOT NULL CHECK (source IN ('delivery', 'import', 'read')),
  CHECK ((source = 'delivery') = (seq IS NOT NULL))
);
-- the same event over a second hook is one row
CREATE UNIQUE INDEX gh_pull_event_once ON hub.gh_pull_event (pull_id, action, at, actor_id, detail) NULLS NOT DISTINCT;

CREATE TABLE hub.gh_label (
  id             bigint      PRIMARY KEY CHECK (id > 0),
  repository_id  bigint      NOT NULL CHECK (repository_id > 0),
  name           text        NOT NULL CHECK (octet_length(name) BETWEEN 1 AND 255),
  color          text        CHECK (color ~ '^[0-9a-fA-F]{6}$'),
  deleted        boolean     NOT NULL DEFAULT false,
  fact_digest    bytea       NOT NULL CHECK (octet_length(fact_digest) = 32),
  seq            bigint      CHECK (seq > 0),
  written_at     timestamptz NOT NULL,
  source         text        NOT NULL CHECK (source IN ('delivery', 'import', 'read')),
  CHECK ((source = 'delivery') = (seq IS NOT NULL))
);
CREATE INDEX gh_label_repository ON hub.gh_label (repository_id);

CREATE TABLE hub.gh_comment (
  id             bigint      PRIMARY KEY CHECK (id > 0),
  repository_id  bigint      NOT NULL CHECK (repository_id > 0),
  number         integer     NOT NULL CHECK (number > 0),
  -- whether the comment's issue is a plain issue or a pull request's (GitHub's marker `issue.pull_request`)
  target         text        NOT NULL CHECK (target IN ('issue', 'pull')),
  author_id      bigint      CHECK (author_id > 0),
  author_login   text        CHECK (octet_length(author_login) BETWEEN 1 AND 100),
  created_at     timestamptz NOT NULL,
  deleted        boolean     NOT NULL DEFAULT false,
  text_seq       bigint      CHECK (text_seq > 0),
  text_digest    bytea       NOT NULL CHECK (octet_length(text_digest) = 32),
  fact_digest    bytea       NOT NULL CHECK (octet_length(fact_digest) = 32),
  seq            bigint      CHECK (seq > 0),
  as_of          timestamptz NOT NULL,
  written_at     timestamptz NOT NULL,
  source         text        NOT NULL CHECK (source IN ('delivery', 'import', 'read')),
  CHECK ((source = 'delivery') = (seq IS NOT NULL))
);
CREATE INDEX gh_comment_issue ON hub.gh_comment (repository_id, number);

CREATE TABLE hub.gh_a38_review (
  id             bigint      PRIMARY KEY CHECK (id > 0),
  repository_id  bigint      NOT NULL CHECK (repository_id > 0),
  number         integer     NOT NULL CHECK (number > 0),
  run            smallint    NOT NULL CHECK (run IN (1, 2)),
  head_sha       text        CHECK (head_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  outcome        text        NOT NULL CHECK (outcome IN ('no_defect', 'defects', 'invalid')),
  defects        integer     CHECK (defects >= 0),
  model          text        CHECK (octet_length(model) BETWEEN 1 AND 200),
  blocks_merge   boolean,
  author_login   text        CHECK (octet_length(author_login) BETWEEN 1 AND 100),
  at             timestamptz NOT NULL,
  -- the comment was deleted or no longer holds a review record; the record's facts stay as they were
  ended          boolean     NOT NULL DEFAULT false,
  seq            bigint      CHECK (seq > 0),
  as_of          timestamptz NOT NULL,
  written_at     timestamptz NOT NULL,
  source         text        NOT NULL CHECK (source IN ('delivery', 'import', 'read')),
  CHECK ((source = 'delivery') = (seq IS NOT NULL)),
  CHECK ((outcome = 'invalid') = (defects IS NULL)),
  CHECK ((outcome = 'defects') = (defects > 0))
);
CREATE INDEX gh_a38_review_issue ON hub.gh_a38_review (repository_id, number);

CREATE TABLE hub.gh_sync_reason (
  id             uuid        PRIMARY KEY,
  kind           text        NOT NULL CHECK (kind IN ('delivery', 'repository', 'pull', 'label', 'comment')),
  -- GitHub's identifier of the object; null for a delivery the projector could not read at all
  object_id      bigint      CHECK (object_id > 0),
  repository_id  bigint      CHECK (repository_id > 0),
  cause          text        NOT NULL CHECK (cause IN ('tie', 'field_missing', 'unreadable', 'failed', 'future')),
  -- the class of the error of a failed projection (`failed`), the field a payload lacks (`field_missing`), `as_of` of
  -- a fact whose time lies more than five minutes after its delivery's arrival (`future`)
  detail         text        CHECK (detail ~ '^[A-Za-z_][A-Za-z0-9_.]{0,99}$'),
  seq            bigint      NOT NULL CHECK (seq > 0),
  opened_at      timestamptz NOT NULL,
  closed_at      timestamptz,
  closed_seq     bigint      CHECK (closed_seq > 0),
  CHECK ((kind = 'delivery') OR object_id IS NOT NULL),
  CHECK ((closed_at IS NULL) = (closed_seq IS NULL))
);
-- the open reasons of an object (the close by a newer fact) with the delivery each names (the supersede by a later
-- failing delivery, a replay's repair up to its delivery) and the check of their running totals
CREATE INDEX gh_sync_reason_open ON hub.gh_sync_reason (kind, object_id) INCLUDE (cause, seq) WHERE closed_at IS NULL;

CREATE TABLE hub.gh_count (
  day      date    NOT NULL,
  outcome  text    NOT NULL CHECK (outcome IN ('projected', 'skipped', 'failed', 'unreadable', 'tie', 'pull',
                                               'review')),
  name     text    NOT NULL CHECK (name ~ '^[a-z][a-z0-9_.]{0,128}$'),
  count    bigint  NOT NULL CHECK (count > 0),
  PRIMARY KEY (day, outcome, name)
);

CREATE TABLE hub.gh_position (
  name        text        PRIMARY KEY CHECK (name IN ('projector', 'compare_pull', 'compare_review')),
  seq         bigint      NOT NULL DEFAULT 0 CHECK (seq >= 0),
  after_id    uuid,
  moved_at    timestamptz,
  -- the projector's rebuild of the mirror (`agent_hub.ghmirror.rebuild`): the operator's marker, the clearing of the
  -- tables and the position up to which the projector replays the stored deliveries; only on the row `projector`
  rebuild_requested_at  timestamptz,
  clearing              boolean     NOT NULL DEFAULT false,
  -- the table the clearing deletes from and its last cleared ID: each batch goes on forward by the key
  clear_table           text        CHECK (clear_table IN ('gh_a38_review', 'gh_comment', 'gh_label', 'gh_pull',
                                                         'gh_repo')),
  cleared_through       bigint      CHECK (cleared_through >= 0),
  replay_until          bigint      CHECK (replay_until >= 0),
  CHECK (clearing = (clear_table IS NOT NULL) AND clearing = (cleared_through IS NOT NULL)),
  CHECK (name = 'projector' OR (rebuild_requested_at IS NULL AND NOT clearing AND replay_until IS NULL))
);
INSERT INTO hub.gh_position (name) VALUES ('projector'), ('compare_pull'), ('compare_review');

CREATE TABLE hub.gh_compare (
  id        uuid        PRIMARY KEY,
  subject   text        NOT NULL CHECK (subject IN ('pull', 'review')),
  cause     text        NOT NULL CHECK (cause IN ('equal', 'repository_unknown', 'not_projected', 'mirror_behind',
                                                  'core_behind', 'projection', 'ended', 'tie')),
  fields    text[]      NOT NULL,
  since     timestamptz NOT NULL
);
CREATE INDEX gh_compare_differs ON hub.gh_compare (subject, cause) WHERE cause <> 'equal';

-- The running totals the figures read (`agent_hub.ghmirror.figures`: the textfile and GET /v1/platform/github-mirror),
-- moved in the same statement and transaction as the rows they total, so no read counts rows that grow with the data:
-- `count` per outcome and name of `gh_count` over every day (the projector's and the comparison's COUNT; a name of an
-- event or action beyond the first `figures.NAMES_MAX` of an outcome is added to the name `other`), `difference` per
-- subject and cause of `gh_compare` (the comparison's COUNT, from the stored cause to the new one), `reason` per kind
-- and cause of the open reasons of `gh_sync_reason` (OPEN, CLOSE, REPAIR). `agent-hub ghmirror totals` checks them
-- against the rows (`agent_hub.ghmirror.totals`).
CREATE TABLE hub.gh_total (
  figure  text    NOT NULL CHECK (figure IN ('count', 'difference', 'reason')),
  label   text    NOT NULL CHECK (label ~ '^[a-z][a-z_]{0,31}$'),
  name    text    NOT NULL CHECK (name ~ '^[a-z][a-z0-9_.]{0,128}$'),
  count   bigint  NOT NULL,
  PRIMARY KEY (figure, label, name)
);

REVOKE ALL ON hub.gh_repo, hub.gh_pull, hub.gh_pull_event, hub.gh_label, hub.gh_comment, hub.gh_a38_review,
  hub.gh_sync_reason, hub.gh_count, hub.gh_position, hub.gh_compare, hub.gh_total FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.gh_repo, hub.gh_pull, hub.gh_label, hub.gh_comment, hub.gh_a38_review,
  hub.gh_sync_reason, hub.gh_count, hub.gh_position, hub.gh_compare, hub.gh_total TO {writer};
GRANT SELECT, INSERT ON hub.gh_pull_event TO {writer};
-- the projector's rebuild empties the tables of the class `projection` in batches before it replays the stored
-- deliveries (`agent_hub.ghmirror.rebuild`, `agent-hub ghmirror rebuild`); nothing else deletes a row of the mirror
GRANT DELETE ON hub.gh_repo, hub.gh_pull, hub.gh_label, hub.gh_comment, hub.gh_a38_review TO {writer};

CREATE TRIGGER gh_pull_event_no_change BEFORE UPDATE OR DELETE ON hub.gh_pull_event
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER gh_pull_event_no_truncate BEFORE TRUNCATE ON hub.gh_pull_event
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.gh_pull_event ENABLE ALWAYS TRIGGER gh_pull_event_no_change;
ALTER TABLE hub.gh_pull_event ENABLE ALWAYS TRIGGER gh_pull_event_no_truncate;
