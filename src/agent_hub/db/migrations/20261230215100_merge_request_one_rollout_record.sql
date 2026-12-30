-- 20261230215100_merge_request_one_rollout_record: the rollout of a release writes no second record of one merge, whichever hub writes it (ADR-1660 section 4, follow-up of #4464)
-- requires: 20261230215000_release_request_one_rollout
--
-- The rollout of a release merged on GitHub inserts a merge request that is `merged` from the start (origin `release`,
-- `agent_hub.merging.requests._insert`). This hub locks the live request of the pull request first and reads the record
-- of the merge at the head after that lock (`_LIVE_LOCK`, `_MERGED_AT`), so it answers the rollout with that record and
-- writes no second one, and it refuses the rollout while a live request of the same head may still become the record
-- (`duplicate`). The hub code from before the follow-up of #4452 reads without that lock: beside this hub during a
-- rolling start, or after a way back to it, its rollout could insert a second `merged` record while a settlement ended
-- the waiting request `merged` as well.
--
-- The trigger `merge_request_one_rollout_record` (`hub.merge_request_one_rollout_record`) refuses, before the insert, a
-- `merged` request of the origin `release` where the organization already holds a `merged` request of the same
-- repository, number and head, or a live one (`queued`, `running`) of that head: exactly what this hub never inserts.
-- The refusal is a `unique_violation`, as the database's own refusal of a second live request; nothing is written, and
-- the person's next approval on this hub is answered with the one record. Other origins and states are left as they
-- are: the executor ends its own request, and the stored rows of before may hold two records of one merge (migration
-- `20261230121000_merge_request_merged_head`), which no unique index could take.
--
-- A restore inserts the exported rows themselves (`agent_hub.restoring`), so the trigger refuses none then.
-- It reads the partial index `merge_request_merged_head` and the unique key `merge_request_live`, at most a few rows.
-- Additive: no stored row is read or changed. The hub deletes no row (rule E-66).

CREATE FUNCTION hub.merge_request_one_rollout_record() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NEW;  -- a restore inserts the exported rows as they were, also two records of before
  END IF;
  IF EXISTS (
    SELECT 1 FROM hub.merge_request WHERE org_id = NEW.org_id AND repo = NEW.repo AND number = NEW.number
      AND head_sha = NEW.head_sha AND state = 'merged'
    UNION ALL
    SELECT 1 FROM hub.merge_request WHERE org_id = NEW.org_id AND repo = NEW.repo AND number = NEW.number
      AND state IN ('queued', 'running') AND head_sha = NEW.head_sha
  ) THEN
    RAISE EXCEPTION 'the merge of this head has a record or a live request already'
      USING ERRCODE = 'unique_violation', CONSTRAINT = 'merge_request_one_rollout_record';
  END IF;
  RETURN NEW;
END
$$;
CREATE TRIGGER merge_request_one_rollout_record BEFORE INSERT ON hub.merge_request
  FOR EACH ROW WHEN (NEW.state = 'merged' AND NEW.origin = 'release')
  EXECUTE FUNCTION hub.merge_request_one_rollout_record();

REVOKE ALL ON FUNCTION hub.merge_request_one_rollout_record() FROM PUBLIC;
