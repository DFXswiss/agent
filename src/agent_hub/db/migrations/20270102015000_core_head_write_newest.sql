-- 20270102015000_core_head_write_newest: the newest write of a branch, and of a task in it, by an index (ADR-1191, HOT-33)
-- transaction: none
--
-- The hub compares the write of a branch whose operation began last with the last deletion of the branch
-- (`agent_hub.pulls.device_writer`, the route `core-writer` of a device). The time is the one the operation's ID names,
-- and the indexes so far order the writes by the time the hub heard of them, so a request read every write the branch
-- ever had. With these two it reads one row each: the newest write of the branch and the newest one of a task.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.core_head_write_newest;
CREATE INDEX CONCURRENTLY core_head_write_newest ON hub.core_head_write (repo_id, branch, operation_id);
DROP INDEX CONCURRENTLY IF EXISTS hub.core_head_write_own;
CREATE INDEX CONCURRENTLY core_head_write_own ON hub.core_head_write (repo_id, branch, task_id, operation_id);
