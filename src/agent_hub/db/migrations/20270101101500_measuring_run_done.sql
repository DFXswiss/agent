-- 20270101101500_measuring_run_done: The runs that ended lately by an index (ADR-2852, ADR-1191)
-- requires: 20261226105500_measuring_runs
-- transaction: none
--
-- `agent_hub.measuring.publish.carried` asks which rows have a fresh result in a pull request of a measuring run. No run
-- is ever deleted (KONZEPT E-66), so without the time of their end it looked at every run the hub keeps. It reads only
-- those that ended within the age of a row now, which this index returns.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.measuring_run while it reads it and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement
-- at a time (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next
-- run drops the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT
-- E-66). The previous hub code neither needs nor is hindered by it.

DROP INDEX CONCURRENTLY IF EXISTS hub.measuring_run_done;
CREATE INDEX CONCURRENTLY measuring_run_done ON hub.measuring_run (repo_id, ended_at) WHERE state = 'done';
