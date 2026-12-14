-- 20261212145030_checkpoint_git_states: Admit the checkpoint states git and git_unsaved: a checkpoint holds no workspace (ADR-072 addendum 2026-12-12).
-- requires: 0037_checkpoint_impossible
--
-- The hub stores no copies of code (rule E-67): a checkpoint carries the conversation and the reference of the
-- session's repositories, never the workspace (`agent_runner.contexts.gitpart.strip`). Its state is `git` when git
-- holds the whole workspace and `git_unsaved` when the workspace had changes git does not hold (or they could not be
-- counted); `git_unsaved` holds a switch of the session's VM to a new golden (`workspace_incomplete`, ADR-093 section
-- 1). The former states stay for the checkpoints sealed before.

ALTER TABLE runner.context_session DROP CONSTRAINT context_session_checkpoint_state_check;
ALTER TABLE runner.context_session ADD CONSTRAINT context_session_checkpoint_state_check
    CHECK (checkpoint_state IN (
        'full', 'partial', 'omitted', 'empty', 'dropped', 'nothing', 'impossible', 'git', 'git_unsaved'));
