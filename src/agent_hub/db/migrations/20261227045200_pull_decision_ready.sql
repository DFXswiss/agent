-- 20261227045200_pull_decision_ready: The head the hub's decision last found ready, for the status of a resting task
-- requires: 20261222132748_e93_pull_decision
--
-- After a push to the base the hub decides again on a head that did not change. The status of a resting task
-- (`agent_hub.attention.pulls`) keeps "waits for a merge" meanwhile, but only for a head the hub found ready. The stored
-- decision holds the newest verdict alone, so `ready_sha` keeps that head: `agent_hub.evaluation.decide` sets it with a
-- decision that names nothing but a person's or the hub's merge, keeps it while the next ones only wait for GitHub's
-- state, and clears it with every other one and when the pull request ends.
--
-- Null for a decision that never found its head ready and for every row until its next decision; the previous hub code
-- names no `ready_sha` and leaves it as it is. Additive: the previous hub code starts on this schema.

ALTER TABLE hub.core_pull_decision ADD COLUMN ready_sha text
  CONSTRAINT core_pull_decision_ready_sha CHECK (ready_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$');
