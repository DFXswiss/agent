-- 20261230215000_release_request_one_rollout: one valid release text rolls a recorded merge out, whatever text asks (ADR-1821 section 7, follow-up of #4464)
-- requires: 20261230120000_release_request_refers
--
-- A merge has one record (`hub.merge_request`), owned by the release text that ordered it (`merge_owner`, the unique
-- index `release_request_merge`). Once that text expired, a later valid text of the same pull request and head refers
-- to the record without owning it, so the release can still be rolled out (migration
-- `20261230120000_release_request_refers`). The approval read the owner alone (`approvals._OWNED`): while the second
-- text was still valid, a third text could refer to the same record as well, and two valid approvals could each order
-- the rollout of one merge. The hub now reads every text ordered with the merge request
-- (`agent_hub.release.approvals._HOLDING`) and refers only while none of them is still valid.
--
-- `release_request_refers` finds the texts that refer to a merge request, as `release_request_merge` finds its owner.
--
-- The trigger `release_request_one_rollout` (`hub.release_request_one_rollout`) refuses the same in the database, so a
-- hub that still reads the owner alone - the previous hub code beside this one during a rolling start, or after a way
-- back to it - orders no second rollout either: a text may refer to a merge request only while no other text ordered
-- with it is valid at the time of the write (`updated_at`, the hub's time of the order). The refusal is a
-- `check_violation`; this hub checks the same before its write (`_order`, `request_ordered`), so its own write passes.
-- The owner's write is left as it is: the unique index admits one owner, and a text is the owner only of the record its
-- own approval created, which no other text refers to yet.
--
-- Additive: no stored row is read or changed, and the previous hub code keeps working except for the write refused
-- here. The hub deletes no row (rule E-66).

CREATE INDEX release_request_refers ON hub.release_request (merge_request_id)
  WHERE merge_request_id IS NOT NULL AND NOT merge_owner;

CREATE FUNCTION hub.release_request_one_rollout() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.merge_request_id IS NULL OR NEW.merge_owner
      OR (OLD.merge_request_id IS NOT DISTINCT FROM NEW.merge_request_id AND NOT OLD.merge_owner) THEN
    RETURN NEW;
  END IF;
  IF EXISTS (
    SELECT 1 FROM hub.release_request WHERE merge_request_id = NEW.merge_request_id AND merge_owner
      AND id <> NEW.id AND not_after > NEW.updated_at
    UNION ALL
    SELECT 1 FROM hub.release_request WHERE merge_request_id = NEW.merge_request_id AND NOT merge_owner
      AND id <> NEW.id AND not_after > NEW.updated_at
  ) THEN
    RAISE EXCEPTION 'another valid release text rolls this merge out already'
      USING ERRCODE = 'check_violation', CONSTRAINT = 'release_request_one_rollout';
  END IF;
  RETURN NEW;
END
$$;
CREATE TRIGGER release_request_one_rollout BEFORE UPDATE ON hub.release_request
  FOR EACH ROW EXECUTE FUNCTION hub.release_request_one_rollout();

REVOKE ALL ON FUNCTION hub.release_request_one_rollout() FROM PUBLIC;
