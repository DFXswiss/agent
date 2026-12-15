-- 20261214225800_core_pull_change_merged: The stored merges of the core pull requests by pull request, for the stage job (TASK-GLANCE).
-- requires: 20261214173809_core_pull_stages
--
-- The job `glance.stages` (`agent_hub.glance.check`) checks a stage that is not reached again when the hub stored the
-- merge of a release pull request into its branch at or after the stage's check: a check that ran before the hub
-- stored a squash- or rebase-merged release as merged could not know it. It asks per release pull request whether its
-- `merged` row of `hub.core_pull_change` is that new; this partial index answers it without reading the change feed by
-- time (`core_pull_change_at`). It holds one row per merged core pull request.

CREATE INDEX core_pull_change_merged ON hub.core_pull_change (repo_id, number, at) WHERE kind = 'merged';
