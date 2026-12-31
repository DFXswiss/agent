-- 20261231094851_release_request_one_rollout_every_record: a text refers to a merge only while no text of any record of that merge is valid (ADR-1821 section 5, Review 2 of #4614)
-- requires: 20261230215000_release_request_one_rollout
--
-- The rows of earlier hub code may hold two `merged` records of one merge (ADR-1660 section 4, note 15), each owned by
-- a text of its own. The rollout refers to the oldest record (`agent_hub.merging.requests._MERGED_AT`), and the trigger
-- `release_request_one_rollout` read the texts of that one record alone: where the owner of the oldest record expired
-- and the owner of the newer one was still valid, a write that refers to the oldest record passed, and the merge had a
-- second valid rollout. The hub now reads the texts of every `merged` record of the same organization, repository,
-- number and head (`agent_hub.release.approvals._HOLDING`); the trigger function reads the same, so the previous hub
-- code during a rolling start, or after a way back to it, orders no second rollout either.
--
-- It reads the merge request by its primary key, its records by the partial index `merge_request_merged_head`, and
-- their texts by `release_request_merge` and `release_request_refers`: a few rows. Only the function is replaced; the
-- trigger, the tables and every stored row stay as they are. The hub deletes no row (rule E-66).

CREATE OR REPLACE FUNCTION hub.release_request_one_rollout() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.merge_request_id IS NULL OR NEW.merge_owner
      OR (OLD.merge_request_id IS NOT DISTINCT FROM NEW.merge_request_id AND NOT OLD.merge_owner) THEN
    RETURN NEW;
  END IF;
  IF EXISTS (
    WITH m (id) AS (
      SELECT NEW.merge_request_id
      UNION
      SELECT o.id FROM hub.merge_request r JOIN hub.merge_request o ON o.org_id = r.org_id AND o.repo = r.repo
        AND o.number = r.number AND o.head_sha = r.head_sha AND o.state = 'merged'
        WHERE r.id = NEW.merge_request_id
    )
    SELECT 1 FROM m JOIN hub.release_request q ON q.merge_request_id = m.id AND q.merge_owner
      AND q.id <> NEW.id AND q.not_after > NEW.updated_at
    UNION ALL
    SELECT 1 FROM m JOIN hub.release_request q ON q.merge_request_id = m.id AND NOT q.merge_owner
      AND q.id <> NEW.id AND q.not_after > NEW.updated_at
  ) THEN
    RAISE EXCEPTION 'another valid release text rolls this merge out already'
      USING ERRCODE = 'check_violation', CONSTRAINT = 'release_request_one_rollout';
  END IF;
  RETURN NEW;
END
$$;

REVOKE ALL ON FUNCTION hub.release_request_one_rollout() FROM PUBLIC;
