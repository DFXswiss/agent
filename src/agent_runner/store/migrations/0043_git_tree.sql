-- What of a session's repository directory is already in git (HOT-37, ADR-111 section 1).
--
-- `runner.git_tree`: per session, repository directory of the workspace and commit, the tree as the runner knows it -
-- `files` is the gzip of the canonical JSON `{path: blob SHA}` of its regular files. A `github.checkout` writes the
-- checked-out commit (`pushed`: it is on GitHub under its ref) and replaces the earlier rows of the directory; a
-- `github.commit` adds its commit (`pushed` false: GitHub holds the object, no branch names it yet); a `github.push`
-- of that commit marks it pushed with its branch. A checkpoint leaves out every file whose content is the blob of the
-- newest pushed row of its directory (`agent_runner.contexts.gitpart`).
CREATE TABLE runner.git_tree (
    session_id uuid NOT NULL,
    dir text NOT NULL,
    commit_sha text NOT NULL CHECK (commit_sha ~ '^[0-9a-f]{40}$'),
    repo text NOT NULL,
    branch text,
    files bytea NOT NULL,
    pushed boolean NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, dir, commit_sha)
);
CREATE INDEX git_tree_updated ON runner.git_tree (updated_at);
