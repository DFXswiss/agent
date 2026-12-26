-- 20261226095416_github_mirror_run_origin: where a mirrored workflow run comes from: its event, branch, head repository and linked pull request's commits (ADR-1661)
-- requires: 20261223224127_github_mirror_owner
--
-- The hub's own writes of `prflow.live` cancel, re-run and approve workflow runs by ID (`agent_hub.prflow.runs`) and
-- read no run from GitHub for it (E-93). Whether a run belongs to a pull request, and whether a fork's held run may be
-- approved, the hub decides from these columns, which every `workflow_run` delivery carries
-- (`agent_hub.ghmirror.checks`, read by `agent_hub.ghmirror.runs`).
--
-- Additive: a row written before keeps them NULL until a newer delivery of its run or a rebuild of the mirror writes it
-- again; NULL proves nothing, so such a run is not approved and, without a linked pull request, neither cancelled nor
-- re-run. `linked_head_sha` and `linked_base_sha` are set only for a run that names exactly one pull request.

ALTER TABLE hub.gh_workflow_run ADD COLUMN event text CHECK (event ~ '^[a-z][a-z0-9_]{0,63}$');
ALTER TABLE hub.gh_workflow_run ADD COLUMN head_branch text CHECK (octet_length(head_branch) BETWEEN 1 AND 255);
ALTER TABLE hub.gh_workflow_run ADD COLUMN head_repository_id bigint CHECK (head_repository_id > 0);
ALTER TABLE hub.gh_workflow_run ADD COLUMN linked_head_sha text
  CHECK (linked_head_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$');
ALTER TABLE hub.gh_workflow_run ADD COLUMN linked_base_sha text
  CHECK (linked_base_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$');
