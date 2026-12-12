-- 20261212201800_checkpoint_references: Keep the repository references of a session's newest checkpoint, the fallback when its git tree rows are gone (ADR-072 addendum 2026-12-12).
-- requires: 20261212145030_checkpoint_git_states
--
-- `context_session.checkpoint_refs`: the `repos` of the `git.json` v2 the session's newest checkpoint carries - per
-- repository directory its repository, branch, pushed commit and unpushed head; references only, no file and no
-- content. When the session's `runner.git_tree` rows are gone, its next checkpoint adopts them again
-- (`agent_runner.contexts.checkpoint`), so the reference is never lost. NULL: no checkpoint of this release yet.

ALTER TABLE runner.context_session ADD COLUMN checkpoint_refs jsonb
    CHECK (checkpoint_refs IS NULL OR jsonb_typeof(checkpoint_refs) = 'array');
