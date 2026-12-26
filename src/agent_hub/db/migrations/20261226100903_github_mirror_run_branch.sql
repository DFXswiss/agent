-- 20261226100903_github_mirror_run_branch: the head branch of a kept workflow run and the reads of a repository's runs by branch (ADR-2032 S4)
-- requires: 20261223224127_github_mirror_owner
--
-- `gh_workflow_run.head_branch` is the branch a run stands on, as GitHub's `workflow_run` delivery names it
-- (`workflow_run.head_branch`), a name and no content (E-67); a branch of a fork is `<repository ID>:<branch>` (no branch
-- name holds a colon), so a fork's `develop` is never read as the repository's own. It is NULL for a row a delivery wrote before this
-- migration, and for a delivery that names none; a rebuild of the mirror fills it from the stored deliveries. The
-- hub's start and re-run of workflows (`agent_hub.workflowruns`, `20261226100904_workflow_run_request`) reads it: at
-- most one heavy run at a time per branch. It is no part of `fact_digest`, so a second hook's copy of a delivery
-- stored before this migration stays the same fact.
--
-- Additive: the previous hub code starts on this schema and writes the column as NULL.

ALTER TABLE hub.gh_workflow_run ADD COLUMN head_branch text CHECK (octet_length(head_branch) BETWEEN 1 AND 300);
-- the newest runs of a repository, and those of one branch (the list, and the run a start of the hub made)
CREATE INDEX gh_workflow_run_newest ON hub.gh_workflow_run (repository_id, owner, created_at, id, attempt);
CREATE INDEX gh_workflow_run_branch ON hub.gh_workflow_run (repository_id, owner, head_branch, created_at, id, attempt);
-- the runs of a repository that have not ended (at most one heavy run at a time)
CREATE INDEX gh_workflow_run_open ON hub.gh_workflow_run (repository_id, owner, as_of) WHERE status <> 'completed';
