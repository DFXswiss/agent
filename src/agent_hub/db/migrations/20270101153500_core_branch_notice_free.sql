-- 20270101153500_core_branch_notice_free: Since when a notice of a branch waits for no earlier one (follow-up of #5147)
-- requires: 20270101133500_core_branch_notice_place
--
-- `core_branch_notice.free_at` is when the notice before it on its branch was sent or given up, NULL for one that never
-- waited. From then on its own time to be sent counts, so a hub that finds it knows that it only waited, also when
-- another hub ended the earlier one.
-- Additive: the previous hub code neither reads nor writes the column.

ALTER TABLE hub.core_branch_notice ADD COLUMN free_at timestamptz;
