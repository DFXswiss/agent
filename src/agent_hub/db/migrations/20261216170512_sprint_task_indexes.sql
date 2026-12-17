-- 20261216170512_sprint_task_indexes: the indexes of the tasks of a sprint and of a topic's backlog, built concurrently
-- requires: 20261216091619_sprints
-- transaction: none
--
-- `task_sprint` holds the tasks of a sprint by rank (a sprint's page and its first tasks in the backlog, the board of
-- the active sprint, the capacity count of a sprint); `task_backlog` the open tasks of a topic in no sprint by rank (the
-- backlog proper, ADR-906 section 4); `task_todo` the tasks of a topic not yet begun by rank (the backlog of a board of
-- another mode), so the backlog's walk along the rank does not pass the completed tasks of the topic's history. Built
-- in the transaction of `20261216091619_sprints` the first two held the SHARE lock of hub.task, which blocks every write
-- of a task, for 15.9 to 18.1 and 51.6 to 54.5 ms at 200,000 tasks (#1393); here they block no writer.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.task while it reads it and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).
-- Only the routes of the feature `work_management` read these columns (whether it is on in an environment is that
-- feature's line in `src/agent_hub/features.json`). At the first run, until the indexes are built - right after the
-- transaction of the other pending files, 15.9 to 18.1 and 51.6 to 54.5 ms at 200,000 tasks - the table `hub.sprint`
-- is new and empty, so no task is in a sprint and a read of a sprint's tasks finds none; only a read of a topic's
-- backlog runs without `task_backlog` for that time. After an interrupted build these routes read without the missing
-- index until the next run builds it.

DROP INDEX CONCURRENTLY IF EXISTS hub.task_sprint;
CREATE INDEX CONCURRENTLY task_sprint ON hub.task (sprint_id, rank) WHERE sprint_id IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.task_backlog;
CREATE INDEX CONCURRENTLY task_backlog ON hub.task (topic_id, rank) WHERE sprint_id IS NULL AND status <> 'completed';

DROP INDEX CONCURRENTLY IF EXISTS hub.task_todo;
CREATE INDEX CONCURRENTLY task_todo ON hub.task (topic_id, rank) WHERE status = 'todo';
