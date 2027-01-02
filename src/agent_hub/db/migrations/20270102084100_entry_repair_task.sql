-- 20270102084100_entry_repair_task: the assignments of the task that repairs them, by an index (ADR-5456, ADR-1191)
-- requires: 20261225111114_entry_repair
-- transaction: none
--
-- The hub asks which rows a task is to repair: for the order of its session in `GET /v1/device/notices`
-- (`agent_hub.notices.row_repair`), at its start (`agent_hub.tasks.repair_starts`) and for its wait
-- (`agent_hub.tasks.repair_due`). No index began with `task_id`, so each of them read every assignment. The table holds
-- at most one row per entry of the lists of the core repositories, and none is ever deleted (KONZEPT E-66).
--
-- The order reads only the newest assignments of its task, a fixed number, so the index holds them in that order: the
-- request stops there and sorts nothing (KONZEPT E-87). The key of the row follows, since one operation may assign
-- several rows at the same time.
--
-- `CREATE INDEX CONCURRENTLY` takes SHARE UPDATE EXCLUSIVE on hub.entry_repair for the two reads of that small table, a
-- lock that holds up neither its readers nor its writers. It waits for the transactions that began before it, each at
-- most the lock timeout of the run. It cannot run in a transaction block: `agent-hub migrate` runs this file after the
-- transaction of the other pending files, one statement at a time (`agent_hub.db.migrate`). So no transaction holds
-- this table and another one: a registration of `task.capture` writes `task_attention` before and after its row here,
-- and no order of the two tables would suit it. An interrupted build leaves an invalid index and the version
-- unrecorded; the next run drops the index and builds it again. An index holds no data of its own: dropping one removes
-- no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.entry_repair_task;
CREATE INDEX CONCURRENTLY entry_repair_task ON hub.entry_repair (task_id, assigned_at DESC, repo_id, list, entry);
