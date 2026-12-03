-- A moved target branch is never a reason to wait (ADR-497, `github.moved_target`).
--
-- `runner.moved_target`: per main session the last turn end the platform checked for a moved target branch as its
-- reason - the ID of its last assistant message (`message_id`), whether that check is final (`final`: no excuse,
-- legitimate, a conflict, nothing to work on, answered or exhausted; otherwise the case is counted and its answer
-- follows), the answers in a row (`answers`, reset by a turn end that is not such a case) and the pull requests named
-- in the answer (`pulls`). It survives a restart of the daemon: a turn end is counted and answered once.
CREATE TABLE runner.moved_target (
    session_id uuid PRIMARY KEY,
    message_id text NOT NULL,
    final boolean NOT NULL,
    answers integer NOT NULL DEFAULT 0 CHECK (answers >= 0),
    pulls text NOT NULL DEFAULT '',
    updated_at timestamptz NOT NULL DEFAULT now()
);
