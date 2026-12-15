-- 20261214184152_handoff_failed_count: count the failed hand-offs of verified webhook deliveries to the pull reader
-- requires: 0100_github_webhooks
--
-- Review 2 of pull request 1168 (ADR-1137 section 3): a hand-off of a stored delivery to the pull reader that fails is
-- rolled back alone and logged; it is now also counted, per UTC day and event, in `hub.github_delivery_count` with the
-- outcome `handoff_failed`, which the monitoring textfile shows as `agent_hub_github_handoff_failures_total` by event and
-- the rule `agent-hub-github-handoff-failed` alerts on. The check of `outcome` takes the new value; every value it
-- allowed before stays allowed, so the previous hub code runs on this schema unchanged.

ALTER TABLE hub.github_delivery_count
  DROP CONSTRAINT github_delivery_count_outcome_check,
  ADD CONSTRAINT github_delivery_count_outcome_check CHECK (outcome IN ('received', 'refused', 'handoff_failed'));
