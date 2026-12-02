-- A moved target branch is never a reason to wait (ADR-497, `github.keeper` step 4b): `runner.branch_keeper.outcome`
-- also takes `findings` - the base took nothing of the branch the keeper can renumber, but the branch's migrations
-- need a change the session makes itself; the keeper tells it without a merge.
ALTER TABLE runner.branch_keeper DROP CONSTRAINT branch_keeper_outcome_check;
ALTER TABLE runner.branch_keeper ADD CONSTRAINT branch_keeper_outcome_check
    CHECK (outcome IN ('merging', 'merged', 'stale', 'conflict', 'behind', 'findings'));
