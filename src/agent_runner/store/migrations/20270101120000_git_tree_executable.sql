-- 20270101120000_git_tree_executable: the execute bits of a session's repository directory in git (ADR-4681 section 8)
-- requires: 0043_git_tree
--
-- `executable` is the gzip of the canonical JSON `{path: "100755"}` of the executable files of the commit, in the form
-- of `files`. NULL: not known whether the directory held git's modes - every row of before, a directory a guest without
-- file modes imported, and a commit whose tree the runner could not learn. Against such a row a changed execute bit
-- cannot be told, so the session's rest answers `unknown` instead of `git`. An older runner leaves the column NULL.
ALTER TABLE runner.git_tree ADD COLUMN executable bytea;
