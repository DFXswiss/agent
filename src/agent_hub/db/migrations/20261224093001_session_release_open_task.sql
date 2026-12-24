-- 20261224093001_session_release_open_task: the open release marks, by task (ADR-1191, #2046)
-- requires: 0103_task_move_marks
-- transaction: none
--
-- The batched read of the needs the moves of some tasks booked (`agent_hub.capacity.room.NEED_BOOKED`, in
-- `room.need_many`) reads the sessions of those tasks whose release mark is open (`... WHERE s.task_id = ANY(...) AND
-- s.release_requested_at IS NOT NULL AND s.release_closed_at IS NULL`). The index `session_release_open` holds those
-- marks by their target, not by task, and `session_task` every session a task ever had. This partial index holds only
-- the open marks, by task, so that read examines no mark that was cleared and no session without one. A session leaves
-- it when its mark is cleared.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.session` and cannot run in a transaction block: it
-- scans the table twice (the build, then the validation of the rows written meanwhile) and waits before each phase,
-- and before it ends, for the transactions that could still use an older view of the table, so a long transaction
-- delays it. `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a
-- time, and a rerun after an interruption runs every statement again, so the drop at the start removes only an invalid
-- or complete `session_release_open_task`. An index holds no data of its own: dropping one removes no row (KONZEPT
-- E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_release_open_task;
CREATE INDEX CONCURRENTLY session_release_open_task ON hub.session (task_id)
  WHERE release_requested_at IS NOT NULL AND release_closed_at IS NULL;
