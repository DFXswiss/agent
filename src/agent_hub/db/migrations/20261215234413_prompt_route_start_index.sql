-- 20261215234413_prompt_route_start_index: the covering indexes of the routing's reads of a task's prompts, built concurrently
-- requires: 20261215234412_prompt_route_start
-- transaction: none
--
-- The routing reads the prompts of a task received since its newest start (`agent_hub.sessions.prompts`,
-- `PROMPTS_SINCE_SQL`). The rows of hub.event carry the sealed prompt and lie in the order the hub received them, so the
-- prompts of one task are spread over the whole table: read from the table, the prompts of a device's 30 tasks took 3.9 s
-- when the pages were not cached (2026-12-15, KONZEPT E-87). `event_task_prompt_route` holds exactly the columns the
-- routing reads (task, receive time, ID, scope, sequence, author) of the prompt events only, in the order of task and
-- receive time: the read is a range of the index, from the index alone (`autovacuum_vacuum_insert_threshold` of
-- hub.event, migration `20261215234412_prompt_route_start`, keeps the visibility map current).
-- `event_task_prompt_seq` holds the task's prompt events by scope in the order of their `scope_seq` with their receive
-- time: the check of a stored start (`prompts.STILL_A_START`) reads only the prompts of the task's workgroup's scope
-- numbered after its `seq_mark`, from the index alone.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.event while it reads it and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.event_task_prompt_route;
CREATE INDEX CONCURRENTLY event_task_prompt_route ON hub.event (task_id, received_at)
  INCLUDE (id, scope_id, scope_seq, author_id) WHERE kind = 'prompt';

DROP INDEX CONCURRENTLY IF EXISTS hub.event_task_prompt_seq;
CREATE INDEX CONCURRENTLY event_task_prompt_seq ON hub.event (task_id, scope_id, scope_seq) INCLUDE (received_at)
  WHERE kind = 'prompt';
