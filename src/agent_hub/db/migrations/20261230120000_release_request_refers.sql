-- 20261230120000_release_request_refers: a release text that rolls out a merge another text ordered (ADR-1821 section 7, ADR-1660 section 4)
-- requires: 20261219170459_release_approvals
--
-- One merge has one record (`hub.merge_request`), and that record is the order of one release text: the unique index
-- `release_request_merge`. A text expires (`not_after`), and the device refuses an update under an expired approval,
-- so where the first text's merge was recorded but its rollout did not finish before it expired, every later valid
-- text of the same pull request and head was refused `request_ordered` for ever, and the release could not be rolled
-- out (follow-up of #4452, point 3 of the second analysis).
--
-- `merge_owner` tells the text that owns the record (true, as every row so far) from one that refers to it (false):
-- the rollout of a recorded merge with a valid text whose owner can no longer be carried out - its text expired - is
-- ordered with the same `merge_request_id` without owning it (`agent_hub.release.approvals._order`), so the merge keeps
-- one record and both texts' rows stay true. `release_request_merge` holds the owners alone, as before.
--
-- Additive: the previous hub code writes owners (the default) and never reads the column. The hub deletes no row
-- (rule E-66).

ALTER TABLE hub.release_request ADD COLUMN merge_owner boolean NOT NULL DEFAULT true;
DROP INDEX hub.release_request_merge;
CREATE UNIQUE INDEX release_request_merge ON hub.release_request (merge_request_id)
  WHERE merge_request_id IS NOT NULL AND merge_owner;
