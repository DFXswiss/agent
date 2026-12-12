-- 20261212201800_checkpoint_references: Keep the repository references of a session's newest checkpoint, the fallback when its git tree rows are gone (ADR-072 addendum 2026-12-12).
-- requires: 20261212145030_checkpoint_git_states
--
-- `context_session.checkpoint_refs`: the `repos` of the `git.json` v2 the session's newest checkpoint carries - per
-- repository directory its repository, branch, pushed commit and unpushed head; references only, no file and no
-- content. When the session's `runner.git_tree` rows are gone, its next checkpoint adopts them again
-- (`agent_runner.contexts.checkpoint`), so the reference is never lost. NULL: no checkpoint of this release yet.

--
-- `context_session.archive_state`: the workspace state of the checkpoint `archive_sha256` names (`git`,
-- `git_unsaved`, or a state of a checkpoint sealed before). An identical export of an older guest - whose state is
-- known only after the archive is stripped - takes it again, so a `dropped`, `impossible` or `nothing` of a request in
-- between never stays next to a taken checkpoint (it would hold the golden switch, ADR-093 section 1). NULL: not known
-- (a checkpoint of a runner before): the export is taken as a new checkpoint.

ALTER TABLE runner.context_session ADD COLUMN checkpoint_refs jsonb
    CHECK (checkpoint_refs IS NULL OR jsonb_typeof(checkpoint_refs) = 'array');
ALTER TABLE runner.context_session ADD COLUMN archive_state text
    CHECK (archive_state IN ('full', 'partial', 'omitted', 'empty', 'git', 'git_unsaved'));
