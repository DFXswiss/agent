-- 20261224120000_pull_decision_rules: The outcome of every rule of a stored decision, and the reads the tree of merge conditions needs (#2505)
-- requires: 20261211124936_auto_merge
-- requires: 20261214110324_core_pulls
-- requires: 20261218170000_merge_requests
-- requires: 20261222132748_e93_pull_decision
-- requires: 20261222193551_pr_link_auto_merge_pull
--
-- The page of a pull request shows every condition of its merge as a tree (`agent_hub.mergepolicy.tree`), each with the
-- state the hub's own decision used. `hub.core_pull_decision` kept only the failing rules (`blockers`); `rules` keeps the
-- outcome of every rule of the same assessment: `{{"head", "stage", "authorization", "rules": [[code, outcome, word]]}}`,
-- where `word` is the fact's own state word (`success`, `missing`, ...) or null. It holds codes and the commit only, never
-- a name, a path, a title or a text (E-67), and no time, so a pass that changes nothing keeps no history version.
--
-- `rules` is null for a decision whose assessment failed and for one the previous hub code wrote first. The previous
-- hub code names no `rules` and leaves those of an existing row as they are; `head` says which commit they judged, so
-- rules of an older commit are never shown as those of the current one.
--
-- `pr_link_auto_merge_by_pull` finds the extra conditions of a pull request's links, `merge_request_by_pull` the last
-- merge request of a pull request and `core_check_usual` the last successful runs of a check, whose median says how long
-- a running one usually takes, each by one range of its index (ADR-1191).
--
-- Additive: the previous hub code starts on this schema. The hub deletes nothing (E-66).

ALTER TABLE hub.core_pull_decision ADD COLUMN rules jsonb
  CONSTRAINT core_pull_decision_rules CHECK (rules IS NULL OR jsonb_typeof(rules) = 'object');
CREATE INDEX pr_link_auto_merge_by_pull ON hub.pr_link_auto_merge (repo_id, number) WHERE repo_id IS NOT NULL;
CREATE INDEX merge_request_by_pull ON hub.merge_request (org_id, repo, number, created_at DESC, id DESC);
CREATE INDEX core_check_usual ON hub.core_check (repo_id, workflow, name, completed_at DESC) INCLUDE (started_at)
  WHERE kind = 'check_run' AND conclusion = 'success' AND started_at IS NOT NULL AND completed_at IS NOT NULL;
