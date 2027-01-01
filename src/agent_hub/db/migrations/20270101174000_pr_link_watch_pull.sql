-- 20270101174000_pr_link_watch_pull: Partial index of the watch rows by their core pull request, so the settings of a link known by its watch row alone are found by the pull request (ADR-695 section 1)
-- transaction: none
-- requires: 20261221213001_pr_watch_pull
--
-- An auto-merge `off` of any link of a pull request holds for the pull request. The setting row of a link keeps its
-- pull request only where an involvement row with a task link says it (`20261222193551_pr_link_auto_merge_pull`); a link
-- that only its watch row and its task tie to the pull request keeps none there, so the hold did not find its `off`
-- (`agent_hub.merging.requests.settings_of`). That question now reads the watch rows by the pull request; no index held
-- them in that order, so it would scan the table for every check.
--
-- `CREATE INDEX CONCURRENTLY` does not block the devices' reports, which write the table, and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement
-- at a time (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next
-- run drops the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT
-- E-66). The previous hub code runs on this schema unchanged.

DROP INDEX CONCURRENTLY IF EXISTS hub.pr_link_watch_pull;
CREATE INDEX CONCURRENTLY pr_link_watch_pull ON hub.pr_link_watch (repo_id, number) WHERE repo_id IS NOT NULL;
