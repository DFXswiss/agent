-- 20261226100903_github_mirror_run_branch: the indexes of the reads of a repository's workflow runs by branch (ADR-2032 S4)
-- requires: 20261226095416_github_mirror_run_origin
--
-- The hub's start and re-run of workflows (`agent_hub.workflowruns`, `20261226100904_workflow_run_request`) lists a
-- repository's newest runs and lets at most one heavy run at a time go per branch. It reads a run's branch and the
-- repository the branch lies in (`head_branch`, `head_repository_id`): a branch is the repository's own only when
-- `head_repository_id` is its ID, so a fork's `develop` never is, and neither is a branch whose repository is NULL.
--
-- Additive: indexes only, the previous hub code runs on this schema.

-- the newest runs of a repository, and those of one branch of it (the list, and the run a start of the hub made)
CREATE INDEX gh_workflow_run_newest ON hub.gh_workflow_run (repository_id, owner, created_at, id, attempt);
CREATE INDEX gh_workflow_run_branch ON hub.gh_workflow_run
  (repository_id, owner, head_repository_id, head_branch, created_at, id, attempt);
-- the runs of a repository that have not ended (at most one heavy run at a time)
CREATE INDEX gh_workflow_run_open ON hub.gh_workflow_run (repository_id, owner, as_of) WHERE status <> 'completed';
