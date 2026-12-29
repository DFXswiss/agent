-- 20261228221200_github_delivery_gap_push: the pushes GitHub lists and the hub did not hold when it looked, by repository and time (ADR-3800)
-- requires: 20261227103500_github_delivery_lost
-- transaction: none
--
-- `gh_delivery_gap_push` holds every gap of a `push` or of an event the list of GitHub did not name, open or closed.
-- Whether a run belongs to a branch or to a tag is proven by the stored pushes around it, so a push that was missed
-- then takes the proof away, also when it was stored later (`agent_hub.workflowruns.origin`). `gh_delivery_gap_lost`
-- leaves out the gaps closed `stored` and those of another owner, and `gh_delivery_gap_given_up` the open ones.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.gh_delivery_gap while it reads it and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement
-- at a time (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next
-- run drops the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT
-- E-66). The previous hub code does not name the index and works on with it.

DROP INDEX CONCURRENTLY IF EXISTS hub.gh_delivery_gap_push;
CREATE INDEX CONCURRENTLY gh_delivery_gap_push ON hub.gh_delivery_gap (repository_id, event, delivered_at)
  WHERE event = 'push' OR event IS NULL;
