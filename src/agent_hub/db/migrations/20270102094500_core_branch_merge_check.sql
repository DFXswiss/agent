-- 20270102094500_core_branch_merge_check: the group of finished pull requests whose merge result is checked now
-- requires: 20270101074000_core_branch_delivered_pushes
--
-- Before the hub merges into a listed branch, the light checks run on the content the branch will have (ADR-1660
-- section 4, "The merge result is checked"). `merge_check` holds what the hub needs for it, one value per branch: the
-- group with its requests and heads, the commit it was built as and since when, the heads in question after a red run and
-- those a red run was traced to (`agent_hub.merging.mergecheck.State`). IDs, numbers, SHAs and times alone.
--
-- Additive: null for every row; a hub from before this migration does not name the column.

ALTER TABLE hub.core_branch ADD COLUMN merge_check jsonb CHECK (jsonb_typeof(merge_check) = 'object');
