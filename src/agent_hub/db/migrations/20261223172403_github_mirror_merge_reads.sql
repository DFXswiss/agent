-- 20261223172403_github_mirror_merge_reads: the synchronizer's read by event of whether a pull request can be merged, kept per head and base pair and compared (ADR-2032 S6)
-- requires: 20261222201947_github_mirror
--
-- The first slice of work package S6 of ADR-2032 (`agent_hub.ghmirror.merges`, docs/platform/github-request-inventory.md
-- sections 4.3 and 8): after a stored `push` to a branch, the job `ghmirror.merges` queues every open pull request of
-- the pull reader's listed repositories whose head or base is that branch, reads GitHub's answer whether each can be
-- merged in batched GraphQL queries (100 per query, at most 5 queries in 10 seconds, asked again after 2, 4, 8, 16 and
-- 30 seconds while GitHub answers unknown), keeps each answer for exactly the head commit and the base branch's tip it
-- was computed for, and compares it with the pull reader's answer for the same pair once it had time to read it. It runs
-- only while the switch `github_mirror_reads` is on (`src/agent_hub/features.json`); nothing reads its answers yet.
--
-- `gh_merge_read` is the queue: one row per listed pull request, opened again by each push that concerns it and closed
-- by its outcome (never deleted). `gh_pull_merge` keeps one row per pull request, head commit and base tip; GitHub's
-- answer for that pair is the fact, written once, and its comparison is set once. `gh_sync_position` is the job's
-- position in `hub.github_delivery_raw`; `gh_sync_count` counts per UTC day and `gh_sync_total` keeps the running
-- totals of those counts, moved in the same statement, which the figures read (a fixed set of names, so a bounded
-- number of rows). No row holds a text, a patch or a file: commit IDs, numbers, states and the reader's names of the
-- repository only.
--
-- The hub's previous code never reads these tables; this migration changes no existing table.

CREATE TABLE hub.gh_merge_read (
  -- the pull reader's repository (`hub.core_repo`) and the pull request's number
  repo_id        uuid        NOT NULL,
  number         integer     NOT NULL CHECK (number > 0),
  org_id         uuid        NOT NULL,
  full_name      text        NOT NULL CHECK (full_name ~ '^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$'),
  -- the newest stored push that opened the read, and whether it moved the pull request's head or its base branch
  seq            bigint      NOT NULL CHECK (seq > 0),
  cause          text        NOT NULL CHECK (cause IN ('head', 'base')),
  round_at       timestamptz NOT NULL,
  -- the next read; null while nothing is to read
  due_at         timestamptz,
  -- the answers `unknown` and the failed reads of the current round
  unknown        smallint    NOT NULL DEFAULT 0 CHECK (unknown BETWEEN 0 AND 5),
  failures       smallint    NOT NULL DEFAULT 0 CHECK (failures BETWEEN 0 AND 3),
  read_at        timestamptz,
  outcome        text        CHECK (outcome IN ('answered', 'unknown', 'closed', 'gone', 'out_of_scope', 'failed')),
  -- the code of a failed read (`agent_hub.pulls.github_app.GitHubAppError.code`, or `invalid_answer`)
  error          text        CHECK (error ~ '^[a-z_]{1,32}$'),
  -- the pair of the last answer
  head_sha       text        CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  base_sha       text        CHECK (base_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  PRIMARY KEY (repo_id, number),
  CHECK ((outcome = 'failed') = (error IS NOT NULL))
);
-- the due reads, oldest first
CREATE INDEX gh_merge_read_due ON hub.gh_merge_read (due_at) WHERE due_at IS NOT NULL;

CREATE TABLE hub.gh_pull_merge (
  -- GitHub's repository ID, the pull request's number, its head commit and the base branch's tip GitHub's answer was
  -- computed for (the parents of its test merge commit for `mergeable`)
  repository_id      bigint      NOT NULL CHECK (repository_id > 0),
  number             integer     NOT NULL CHECK (number > 0),
  head_sha           text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  base_sha           text        NOT NULL CHECK (base_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  -- the base commit GitHub records on the pull request (`baseRefOid`), which does not follow the base branch's tip;
  -- the pull reader keeps its answer under it (`hub.core_pull.mergeable_base_sha`), so the comparison matches by it
  recorded_base_sha  text        NOT NULL CHECK (recorded_base_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  -- the pull reader's repository of the read (`hub.core_repo`)
  repo_id            uuid        NOT NULL,
  mergeable          text        NOT NULL CHECK (mergeable IN ('mergeable', 'conflicting')),
  seq                bigint      NOT NULL CHECK (seq > 0),
  read_at            timestamptz NOT NULL,
  source             text        NOT NULL DEFAULT 'read' CHECK (source = 'read'),
  -- the comparison with the pull reader's answer: due once the reader had time to read the same pair, then its cause
  compare_due_at     timestamptz,
  compare_cause      text        CHECK (compare_cause IN ('equal', 'differs', 'other_pair', 'core_unanswered',
                                                          'core_missing')),
  compared_at        timestamptz,
  PRIMARY KEY (repository_id, number, head_sha, base_sha),
  CHECK ((compare_cause IS NULL) = (compared_at IS NULL)),
  CHECK (compare_due_at IS NULL OR compare_cause IS NULL)
);
-- the due comparisons, oldest first
CREATE INDEX gh_pull_merge_compare_due ON hub.gh_pull_merge (compare_due_at) WHERE compare_due_at IS NOT NULL;

CREATE TABLE hub.gh_sync_position (
  name      text        PRIMARY KEY CHECK (name IN ('merge_push')),
  seq       bigint      NOT NULL DEFAULT 0 CHECK (seq >= 0),
  -- null until the first pass, which starts at the newest stored delivery instead of reading every older push
  moved_at  timestamptz
);
INSERT INTO hub.gh_sync_position (name) VALUES ('merge_push');

CREATE TABLE hub.gh_sync_count (
  day    date    NOT NULL,
  kind   text    NOT NULL CHECK (kind IN ('push', 'read', 'compare')),
  name   text    NOT NULL CHECK (name ~ '^[a-z][a-z_]{0,31}$'),
  count  bigint  NOT NULL CHECK (count > 0),
  PRIMARY KEY (day, kind, name)
);

-- the running totals of `gh_sync_count` over every day, moved in the same statement as the day's row
CREATE TABLE hub.gh_sync_total (
  kind   text    NOT NULL CHECK (kind IN ('push', 'read', 'compare')),
  name   text    NOT NULL CHECK (name ~ '^[a-z][a-z_]{0,31}$'),
  count  bigint  NOT NULL CHECK (count >= 0),
  PRIMARY KEY (kind, name)
);

REVOKE ALL ON hub.gh_merge_read, hub.gh_pull_merge, hub.gh_sync_position, hub.gh_sync_count, hub.gh_sync_total
  FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.gh_merge_read, hub.gh_pull_merge, hub.gh_sync_position, hub.gh_sync_count,
  hub.gh_sync_total TO {writer};
