-- 20261223234000_github_mirror_reviews: the mirror of a pull request's reviews and review threads (ADR-2032 S3b, #2258)
-- requires: 20261222201947_github_mirror
-- requires: 20261223164829_github_mirror_checks
-- requires: 20261223224127_github_mirror_owner
--
-- While the switch `github_mirror` is on, the job `ghmirror.project` also projects the stored deliveries
-- `pull_request_review`, `pull_request_review_comment` and `pull_request_review_thread` (`agent_hub.ghmirror.reviews`,
-- `agent_hub.ghmirror.reviewstore`) into the two tables below. The columns are those the hub's readers of today read
-- of a review (`agent_hub.automerge.rules.reviews.review_of`, `agent_runner.github.merge._review`: author, state,
-- commit, submission time) and of a review thread (`agent_cli.a38_review.unresolved_thread_reasons`: whether it is
-- resolved), nothing else; no text is a column. Every row is bound to the GitHub owner whose hook spoke for its
-- delivery, the owner part of its key (`20261223224127_github_mirror_owner`). No reader reads these tables yet.
--
-- - `gh_review`: S3a's order rule (`agent_hub.ghmirror.store.decide`): the later submission time (`as_of`) wins, the
--   same digest is the same fact, a different one is a tie kept as the larger digest with the reason `tie`; a dismissal
--   is final, as a deletion is, since GitHub keeps the submission time of a dismissed review.
-- - `gh_review_thread`: one row per thread, by the ID of its first review comment. A thread payload carries no time of
--   its resolution, so each delivery's fact is merged into the row in one statement and every order of the deliveries
--   ends in the same row: `resolution` NULL while no thread event named it, the one state all named, `conflict` once
--   two named different states; `seq` and `written_at` are those of the latest delivery. Only `resolved` lets a
--   consumer read the thread as resolved.
--
-- Both are of the class `projection` (`agent_hub.storage.history`), rebuilt from `hub.github_delivery_raw` by the
-- projector itself (`agent_hub.ghmirror.rebuild`, which empties them too); nothing else deletes a row. The kinds of
-- `gh_sync_reason` (NOT VALID, below) and the tables a rebuild clears are widened to the reviews'; every stored row
-- satisfies the narrower constraints they replace. The projector's rebuild is requested, so the reviews of the deliveries stored before this
-- migration, which the projector counted as skipped, are projected as well.

CREATE TABLE hub.gh_review (
  id             bigint      NOT NULL CHECK (id > 0),
  owner          text        NOT NULL CHECK (owner ~ '^[a-z0-9][a-z0-9-]{0,38}$'),
  repository_id  bigint      NOT NULL CHECK (repository_id > 0),
  number         integer     NOT NULL CHECK (number > 0),
  author_id      bigint      CHECK (author_id > 0),
  author_login   text        CHECK (octet_length(author_login) BETWEEN 1 AND 100),
  -- upper case, as GitHub's list of a pull request's reviews names it (APPROVED, CHANGES_REQUESTED, DISMISSED, ...)
  state          text        NOT NULL CHECK (state ~ '^[A-Z_]{1,32}$'),
  commit_id      text        CHECK (commit_id ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
  fact_digest    bytea       NOT NULL CHECK (octet_length(fact_digest) = 32),
  seq            bigint      CHECK (seq > 0),
  as_of          timestamptz NOT NULL,
  written_at     timestamptz NOT NULL,
  source         text        NOT NULL CHECK (source IN ('delivery', 'import', 'read')),
  CHECK ((source = 'delivery') = (seq IS NOT NULL)),
  PRIMARY KEY (id, owner)
);

CREATE TABLE hub.gh_review_thread (
  -- the ID of the thread's first review comment
  id             bigint      NOT NULL CHECK (id > 0),
  owner          text        NOT NULL CHECK (owner ~ '^[a-z0-9][a-z0-9-]{0,38}$'),
  repository_id  bigint      NOT NULL CHECK (repository_id > 0),
  number         integer     NOT NULL CHECK (number > 0),
  resolution     text        CHECK (resolution IN ('resolved', 'unresolved', 'conflict')),
  seq            bigint      CHECK (seq > 0),
  written_at     timestamptz NOT NULL,
  source         text        NOT NULL CHECK (source IN ('delivery', 'import', 'read')),
  CHECK ((source = 'delivery') = (seq IS NOT NULL)),
  PRIMARY KEY (id, owner)
);

-- The kinds of `gh_sync_reason` are widened NOT VALID, like every earlier widening of a check (0010_agent_access,
-- 20261219160000_audit_read_wait_repeat): the table is retained, so a validation would scan all of it under the lock
-- of the change, and every stored row has a kind of the narrower check, which still holds for it. `gh_position` holds
-- one row, so its check is replaced as before.
ALTER TABLE hub.gh_sync_reason DROP CONSTRAINT gh_sync_reason_kind_check;
ALTER TABLE hub.gh_sync_reason ADD CONSTRAINT gh_sync_reason_kind_check CHECK (kind IN ('delivery', 'repository',
  'pull', 'label', 'comment', 'check_run', 'status', 'workflow_run', 'pull_review', 'review_thread')) NOT VALID;
ALTER TABLE hub.gh_position DROP CONSTRAINT gh_position_clear_table_check;
ALTER TABLE hub.gh_position ADD CONSTRAINT gh_position_clear_table_check CHECK (clear_table IN ('gh_a38_review',
  'gh_comment', 'gh_label', 'gh_pull', 'gh_repo', 'gh_check_run', 'gh_status', 'gh_workflow_run', 'gh_review',
  'gh_review_thread'));

REVOKE ALL ON hub.gh_review, hub.gh_review_thread FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.gh_review, hub.gh_review_thread TO {writer};
-- the projector's rebuild empties the tables of the class `projection` in batches before it replays the stored
-- deliveries (`agent_hub.ghmirror.rebuild`, `agent-hub ghmirror rebuild`); nothing else deletes a row of the mirror
GRANT DELETE ON hub.gh_review, hub.gh_review_thread TO {writer};

-- the reviews of the deliveries stored before (header); nothing to replay when the projector never moved
UPDATE hub.gh_position SET rebuild_requested_at = now()
  WHERE name = 'projector' AND (seq > 0 OR replay_until IS NOT NULL OR clearing);
