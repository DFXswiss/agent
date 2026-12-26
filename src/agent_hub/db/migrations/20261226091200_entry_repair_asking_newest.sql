-- 20261226091200_entry_repair_asking_newest: The newest assignments of one task by an index (ADR-2778, ADR-1191)
-- requires: 20261225111114_entry_repair
-- transaction: none
--
-- The registration of `task.capture` counts the open assignments of the asking task under the audit lock. No row of
-- hub.entry_repair is ever deleted (KONZEPT E-66), so the count read every assignment the task ever made.
-- `agent_hub.tasks.repairs.OPEN_OF_TASK` counts among its newest `COUNTED` now, which this index returns in order. It
-- begins with the column of `entry_repair_asking`, whose place it takes; the previous hub code can use it as well.
-- This file only builds the new index; `20261226133500_entry_repair_asking_drop` drops the old one afterwards.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.entry_repair while it reads it and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement
-- at a time (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next
-- run drops the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT
-- E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.entry_repair_asking_newest;
CREATE INDEX CONCURRENTLY entry_repair_asking_newest ON hub.entry_repair (asking_task_id, assigned_at DESC);
