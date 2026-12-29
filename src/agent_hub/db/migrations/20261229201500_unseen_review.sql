-- 20261229201500_unseen_review: a review record of a head the hub does not keep yet counts for nothing until the hub keeps it, and the time a verdict that waits for that first came (ADR-4405)
-- requires: 20261226150000_review_carry
-- requires: 20261229161742_pull_record_pull_head_read
--
-- - `pull_record`, kind `unseen_review`: a review record whose head no observation of the hub has named when its wait
--   ended. It has the facts of a review and its findings. It is a kind of its own, as `carried_review` is: every
--   statement that decides something names the kinds it counts, so none counts it, the statements of the previous hub code
--   included, and no row is ever changed. When the hub takes that head and the record would be accepted then, the
--   transaction that moves the head writes the `review` with the same facts, giver and findings beside it, at its time
--   (`agent_hub.records.unseen`), which counts as every other. At most one per run and head (`pull_record_unseen`,
--   outside the core repositories `pull_record_outside_unseen`), the indexes that write reads.
-- - `pull_record_wait`: when a verdict that waits for an observation of the hub first came, by its operation, in the hub's
--   own time. The registration itself is rolled back while it waits, so the row names an operation the hub may not hold
--   and has no reference. Written once, never changed.
--
-- Additive: the previous hub code writes neither the new kind nor the table, and no statement of it that decides counts
-- the kind. Its pages of the records of a pull request name no kinds, though: after a rollback of the hub they answer an
-- `unseen_review` as it is stored, a kind outside their contract, and the web client refuses the page of a pull request
-- that has one until the hub is rolled forward again. Nothing is lost.

ALTER TABLE hub.pull_record
  DROP CONSTRAINT pull_record_kind_check,
  ADD CONSTRAINT pull_record_kind_check
    CHECK (kind IN ('review', 'local_ci', 'visual_review', 'release', 'closing', 'notice', 'carried_review',
                    'unseen_review')),
  DROP CONSTRAINT pull_record_review_facts,
  ADD CONSTRAINT pull_record_review_facts CHECK (
    (kind IN ('review', 'carried_review', 'unseen_review')) = (run IS NOT NULL)
    AND num_nonnulls(run, passes, models, blockers, todos, hints) IN (0, 6)
  );

CREATE UNIQUE INDEX pull_record_unseen ON hub.pull_record (repo_id, number, head_sha, run)
  WHERE kind = 'unseen_review';
CREATE UNIQUE INDEX pull_record_outside_unseen ON hub.pull_record (pull_id, head_sha, run)
  WHERE kind = 'unseen_review';

CREATE TABLE hub.pull_record_wait (
  operation_id  uuid         PRIMARY KEY,
  org_id        uuid         NOT NULL,
  first_at      timestamptz  NOT NULL
);

REVOKE ALL ON hub.pull_record_wait FROM PUBLIC;
GRANT SELECT, INSERT ON hub.pull_record_wait TO {writer};

CREATE TRIGGER pull_record_wait_no_change BEFORE UPDATE OR DELETE ON hub.pull_record_wait
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER pull_record_wait_no_truncate BEFORE TRUNCATE ON hub.pull_record_wait
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.pull_record_wait ENABLE ALWAYS TRIGGER pull_record_wait_no_change;
ALTER TABLE hub.pull_record_wait ENABLE ALWAYS TRIGGER pull_record_wait_no_truncate;
