-- 20261226150000_review_carry: a review record carried over to a head that only takes the base branch in, and the comparison that decided it (ADR-2930)
-- requires: 20261223213000_pull_record_pull
-- requires: 20261224090002_pull_record_automerge_class
--
-- - `pull_record`, kind `carried_review`: the copy of a clean review record for a later head whose own change is the
--   same. It has the facts of a review (run, passes, models, class; no finding), `carried_from` names the record of the
--   review, `carried_head` the head that was reviewed and `carried_proof` what proved it: `patch` (every file has the
--   same patch) or `lists` (a list of test runs or response times holds both sides as well). It is a kind of its own, so a review of
--   the head itself still finds its place in `pull_record_review` and counts instead, and the previous hub code keeps
--   its statements: it does not count the kind. At most one per run and head (`pull_record_carried`, outside the core
--   repositories `pull_record_outside_carried`). `carried_from` is a
--   plain ID of the same table: a restore writes the rows in any order.
-- - `pull_record_comparison`: one comparison per head and run, kept whatever it found, so a head is compared once and the
--   page names why a review lapsed. `reviewed_head` and `record_id` name the review; exactly one of `proof` and `reason`
--   is set; `old_base` and `new_base` are the merge bases compared, where they were read. SHAs and codes only: no file
--   name and no content of a repository. Like a record it names a core repository or the row of a pull request outside
--   them (`pull_record_comparison_place`). Append-only.
-- - `pull_record_pull_head_at`: the pull requests outside the core repositories whose head was named last, for the
--   comparison of their heads.
--
-- Additive: the previous hub code neither reads nor writes the new columns, kind and table.

ALTER TABLE hub.pull_record
  ADD COLUMN carried_from uuid NULL,
  ADD COLUMN carried_head text NULL CONSTRAINT pull_record_carried_head
    CHECK (carried_head ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  ADD COLUMN carried_proof text NULL CONSTRAINT pull_record_carried_proof CHECK (carried_proof IN ('patch', 'lists')),
  DROP CONSTRAINT pull_record_kind_check,
  ADD CONSTRAINT pull_record_kind_check
    CHECK (kind IN ('review', 'local_ci', 'visual_review', 'release', 'closing', 'notice', 'carried_review')),
  DROP CONSTRAINT pull_record_review_facts,
  ADD CONSTRAINT pull_record_review_facts CHECK (
    (kind IN ('review', 'carried_review')) = (run IS NOT NULL)
    AND num_nonnulls(run, passes, models, blockers, todos, hints) IN (0, 6)
  ),
  ADD CONSTRAINT pull_record_carried_facts CHECK (
    (kind = 'carried_review') = (carried_from IS NOT NULL)
    AND num_nonnulls(carried_from, carried_head) IN (0, 2)
    AND (carried_from IS NULL) = (carried_proof IS NULL)
    AND (carried_from IS NULL OR (blockers + todos + hints = 0 AND carried_head <> head_sha))
  );

CREATE UNIQUE INDEX pull_record_carried ON hub.pull_record (repo_id, number, head_sha, run)
  WHERE kind = 'carried_review';
CREATE UNIQUE INDEX pull_record_outside_carried ON hub.pull_record (pull_id, head_sha, run)
  WHERE kind = 'carried_review';
CREATE INDEX pull_record_pull_head_at ON hub.pull_record_pull (org_id, head_at);

CREATE TABLE hub.pull_record_comparison (
  org_id         uuid        NOT NULL,
  repo_id        uuid        NULL REFERENCES hub.core_repo (id),
  pull_id        uuid        NULL REFERENCES hub.pull_record_pull (id),
  number         integer     NOT NULL CHECK (number > 0),
  head_sha       text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  run            smallint    NOT NULL CHECK (run IN (1, 2)),
  reviewed_head  text        NOT NULL CHECK (reviewed_head ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  record_id      uuid        NOT NULL REFERENCES hub.pull_record (id),
  proof          text        NULL CHECK (proof IN ('patch', 'lists')),
  reason         text        NULL
                 CHECK (reason IN ('own_commit', 'other_branch', 'too_many', 'own_change', 'too_large', 'unreadable',
                                   'retargeted')),
  old_base       text        NULL CHECK (old_base ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  new_base       text        NULL CHECK (new_base ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  at             timestamptz NOT NULL,
  PRIMARY KEY (record_id, head_sha),
  CONSTRAINT pull_record_comparison_place CHECK (num_nonnulls(repo_id, pull_id) = 1),
  CONSTRAINT pull_record_comparison_head UNIQUE (repo_id, number, head_sha, run),
  CONSTRAINT pull_record_comparison_outside UNIQUE (pull_id, head_sha, run),
  CONSTRAINT pull_record_comparison_outcome CHECK (num_nonnulls(proof, reason) = 1),
  CONSTRAINT pull_record_comparison_bases CHECK (proof IS NULL OR num_nonnulls(old_base, new_base) = 2)
);

REVOKE ALL ON hub.pull_record_comparison FROM PUBLIC;
GRANT SELECT, INSERT ON hub.pull_record_comparison TO {writer};

CREATE TRIGGER pull_record_comparison_no_change BEFORE UPDATE OR DELETE ON hub.pull_record_comparison
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER pull_record_comparison_no_truncate BEFORE TRUNCATE ON hub.pull_record_comparison
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.pull_record_comparison ENABLE ALWAYS TRIGGER pull_record_comparison_no_change;
ALTER TABLE hub.pull_record_comparison ENABLE ALWAYS TRIGGER pull_record_comparison_no_truncate;
