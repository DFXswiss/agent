-- Review of HOT-43 (runner migration 0048, `github.keeper`, `github.merge_prep`):
--
-- - `runner.branch_keeper.outcome` also takes `merging`: the keeper writes the row with the merge commit's SHA before
--   it moves the branch, and sets `merged` or `stale` after the workspace import. A daemon that stopped in between
--   leaves a `merging` row, which the next round finishes instead of finding the branch "up to date" and never telling
--   the session: a branch that contains the merge commit is `stale` (the notice asks to check out the branch, the
--   workspace import is unknown), else the row goes.
-- - `runner.workspace_state.artefacts`: the build artefacts (`github.artefacts`) the remembered tree tracks. The
--   workspace digest leaves out only the artefacts the compared tree does not track, so a change or deletion of a
--   tracked one makes the workspace dirty. Rows of before hold none and compare as they did.
ALTER TABLE runner.branch_keeper DROP CONSTRAINT branch_keeper_outcome_check;
ALTER TABLE runner.branch_keeper ADD CONSTRAINT branch_keeper_outcome_check
    CHECK (outcome IN ('merging', 'merged', 'stale', 'conflict', 'behind'));
ALTER TABLE runner.workspace_state ADD COLUMN artefacts jsonb NOT NULL DEFAULT '[]'::jsonb;
