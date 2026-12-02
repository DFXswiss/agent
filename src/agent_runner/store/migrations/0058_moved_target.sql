-- A moved target branch is never a reason to wait (ADR-497, `github.moved_target`, `github.keeper`).
--
-- - `runner.moved_target`: per main session the last turn end the platform checked for a moved target branch as its
--   reason - the ID of its last assistant message (`message_id`, '' for a turn without one), whether that check is
--   final (`final`: no excuse, legitimate, a conflict, nothing to work on, answered or exhausted; otherwise the case is
--   counted and its answer follows), the answers in a row (`answers`, reset by a turn end that is not such a case) and
--   the pull requests named in the answer (`pulls`); `updated_at` against the session's last accepted prompt tells
--   whether a turn started since. It survives a restart of the daemon: a turn end is counted and answered once.
-- - `runner.branch_keeper.outcome` also takes `findings`: the base took nothing of the branch the keeper can renumber,
--   but the branch's migrations need a change the session makes itself; the keeper tells it without a merge.
CREATE TABLE runner.moved_target (
    session_id uuid PRIMARY KEY,
    message_id text NOT NULL,
    final boolean NOT NULL,
    answers integer NOT NULL DEFAULT 0 CHECK (answers >= 0),
    pulls text NOT NULL DEFAULT '',
    updated_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE runner.branch_keeper DROP CONSTRAINT branch_keeper_outcome_check;
ALTER TABLE runner.branch_keeper ADD CONSTRAINT branch_keeper_outcome_check
    CHECK (outcome IN ('merging', 'merged', 'stale', 'conflict', 'behind', 'findings'));
