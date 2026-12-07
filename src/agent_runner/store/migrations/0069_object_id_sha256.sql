-- Object IDs of SHA-256 repositories (`git init --object-format=sha256`): GitHub answers 64 lower-case hex digits for
-- every object of such a repository, 40 for a SHA-1 repository (`agent_runner.github.gitobj.OID_RE`). The commit
-- columns of `runner.merge_prep` and `runner.workspace_state` (0027_merge_prep) and of `runner.git_tree`
-- (0043_git_tree) accepted 40 digits only, so a checkout, commit or merge preparation of a SHA-256 repository failed
-- when it recorded its commit. They accept exactly 40 or 64 digits now; every stored row has 40 and stays valid.
ALTER TABLE runner.merge_prep DROP CONSTRAINT merge_prep_head_sha_check;
ALTER TABLE runner.merge_prep ADD CONSTRAINT merge_prep_head_sha_check
    CHECK (head_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$');
ALTER TABLE runner.merge_prep DROP CONSTRAINT merge_prep_base_sha_check;
ALTER TABLE runner.merge_prep ADD CONSTRAINT merge_prep_base_sha_check
    CHECK (base_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$');
ALTER TABLE runner.merge_prep DROP CONSTRAINT merge_prep_merge_base_sha_check;
ALTER TABLE runner.merge_prep ADD CONSTRAINT merge_prep_merge_base_sha_check
    CHECK (merge_base_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$');
ALTER TABLE runner.merge_prep DROP CONSTRAINT merge_prep_commit_sha_check;
ALTER TABLE runner.merge_prep ADD CONSTRAINT merge_prep_commit_sha_check
    CHECK (commit_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$');
ALTER TABLE runner.workspace_state DROP CONSTRAINT workspace_state_commit_sha_check;
ALTER TABLE runner.workspace_state ADD CONSTRAINT workspace_state_commit_sha_check
    CHECK (commit_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$');
ALTER TABLE runner.git_tree DROP CONSTRAINT git_tree_commit_sha_check;
ALTER TABLE runner.git_tree ADD CONSTRAINT git_tree_commit_sha_check
    CHECK (commit_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$');
