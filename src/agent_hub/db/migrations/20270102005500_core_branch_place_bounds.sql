-- 20270102005500_core_branch_place_bounds: the last push and the last deletion of a branch, each with its bounds (HOT-33, follow-up of #5282)
-- requires: 20270101150500_core_branch_place_unknown
--
-- `hub.core_branch_place` held one time for a push and a deletion together. A delivery without GitHub's time moved it for
-- both, so a push took away the proof that a task made the branch again after its deletion, and the answer depended on
-- the order of the deliveries (`agent_hub.pulls.handoff.PLACE`). `pushed_from` and `deleted_from` are the newest time
-- GitHub named for one, `pushed_until` and `deleted_until` the latest time one can have happened; null where there is
-- none. `judged_at` repeats `at` of the delivery the bounds were written with: a hub of before writes `at` without them,
-- and its rows, like the rows kept so far, are read by `present`, `at` and `pushed_at` until the next delivery.
-- Additive: no row changes here. None of the times alone is a version of the row (`hub.keep_row`), as before.

ALTER TABLE hub.core_branch_place
  ADD COLUMN pushed_from timestamptz,
  ADD COLUMN pushed_until timestamptz,
  ADD COLUMN deleted_from timestamptz,
  ADD COLUMN deleted_until timestamptz,
  ADD COLUMN judged_at timestamptz;

DROP TRIGGER core_branch_place_history ON hub.core_branch_place;
CREATE TRIGGER core_branch_place_history AFTER UPDATE OR DELETE ON hub.core_branch_place
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'repo_id,name', '', '', '', 'at,pushed_at,pushed_from,pushed_until,deleted_from,deleted_until,judged_at');
