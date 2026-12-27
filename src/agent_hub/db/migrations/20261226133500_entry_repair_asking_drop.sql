-- 20261226133500_entry_repair_asking_drop: The first index of a task's assignments goes once the ordered one exists (ADR-2778, ADR-1191)
-- requires: 20261226091200_entry_repair_asking_newest
-- transaction: none
--
-- `20261226091200_entry_repair_asking_newest` built `entry_repair_asking_newest`, which begins with the same column and
-- serves the count of a task's open assignments (`agent_hub.tasks.repairs.OPEN_OF_TASK`). The index
-- `entry_repair_asking` of `20261225111114_entry_repair` is then no longer read. It is dropped in a file of its own,
-- after the version of the new index is recorded, so the count always has an index, also that of the previous hub code:
-- a rerun of this file after an interruption finds the old index gone or still there, and the new one is never touched
-- here.
--
-- `DROP INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files (`agent_hub.db.migrate`). An
-- index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.entry_repair_asking;
