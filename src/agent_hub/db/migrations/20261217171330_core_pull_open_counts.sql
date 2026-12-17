-- 20261217171330_core_pull_open_counts: a covering partial index of the open pull requests' counts for the summary of the core repositories (ADR-1137 section 7, ADR-1191)
-- transaction: none
--
-- The summary of the core repositories (`GET /v1/orgs/{org}/pulls/summary`, `agent_hub.pulls.read.SUMMARY`) counts
-- the open pull requests of every listed repository by class, `counted`, `merge_ready` and `release`. Over
-- `core_pull_open_class` (repo_id, class) each count read every open row from the table; at 50 repositories with
-- 1,000 open pull requests each that was 50,000 heap rows per call, 37 ms of its statement on a work VM and about 100
-- ms on GitHub's runners. This index carries the counted columns as well, so the counts are read from the index alone
-- (an index-only scan where the visibility map allows it). Its key is the key of `core_pull_open_class`, which it
-- replaces: every read that used that index can use this one.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table while it reads it, and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one
-- statement at a time (`agent_hub.db.migrate`). A build that was interrupted leaves an invalid index and the version
-- unrecorded; the next run drops the index and builds it again. An index holds no data of its own: dropping one
-- removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.core_pull_open_counts;
CREATE INDEX CONCURRENTLY core_pull_open_counts ON hub.core_pull (repo_id, class)
  INCLUDE (counted, merge_ready, release) WHERE state = 'open';
DROP INDEX CONCURRENTLY IF EXISTS hub.core_pull_open_class;
