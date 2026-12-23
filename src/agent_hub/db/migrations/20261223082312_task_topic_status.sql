-- 20261223082312_task_topic_status: the index of a topic's tasks by status, built concurrently, for the moves of V-PR2190-b
-- requires: 20261223082311_topic_move
-- transaction: none
--
-- The job `workflows.moves` takes the next tasks of a topic that hold one status in the order of their IDs, and a
-- change of a topic's workflow and an archive ask whether a topic's tasks hold a status (`agent_hub.workflows.moves`,
-- migration `20261223082311_topic_move`). Without an index by topic and status each such read walked every task of
-- the topic: 135 to 207 ms at 100,000 tasks (inventory V-PR2190-b). With `task_topic_status` each is a probe of the index,
-- and the next tasks of a step come in the index's order.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table while it reads it, and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one
-- statement at a time (`agent_hub.db.migrate`). A build that was interrupted leaves an invalid index and the version
-- unrecorded; the next run drops the index and builds it again. An index holds no data of its own: dropping one
-- removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.task_topic_status;
CREATE INDEX CONCURRENTLY task_topic_status ON hub.task (topic_id, status_id, id) WHERE status_id IS NOT NULL;
