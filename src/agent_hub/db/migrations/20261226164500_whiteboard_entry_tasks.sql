-- 20261226164500_whiteboard_entry_tasks: the entries of a workgroup's tasks, newest first (ADR-1191, #2893)
-- transaction: none
--
-- The list of the whiteboard entries (`agent_hub.whiteboards.read.list_entries`) takes the first entries of each place
-- the reader may see and merges them. `whiteboard_entry_scope` holds the entries of an organization's level, of a
-- workgroup's level and of one task in the order of their time, but the task level of a workgroup only task by task, so
-- the newest entries of all its tasks needed every one of them. This partial index holds them by workgroup; an entry of
-- another level does not touch it, and an entry's workgroup, level and time never change.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.whiteboard_entry while it reads it and cannot run in a
-- transaction block: it scans the table twice and waits for the transactions that could still use an older view of the
-- table, so a long transaction delays it. `agent-hub migrate` runs this file after the transaction of the other pending
-- files, one statement at a time, and a rerun after an interruption runs every statement again, so the drop at the start
-- removes only an invalid or complete `whiteboard_entry_tasks`. An index holds no data of its own: dropping one removes
-- no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.whiteboard_entry_tasks;
CREATE INDEX CONCURRENTLY whiteboard_entry_tasks ON hub.whiteboard_entry (wg_id, created_at DESC, id DESC) WHERE level = 'task';
