-- 20261223205701_task_topic_status: the index of a topic's tasks by status, built concurrently, for the moves of V-PR2190-b
-- requires: 20261223205700_topic_move
-- transaction: none
--
-- The job `workflows.moves` takes the next tasks of a topic that hold one status in the order of their IDs, and a
-- change of a topic's workflow and an archive ask whether a topic's tasks hold a status (`agent_hub.workflows.moves`,
-- migration `20261223205700_topic_move`). Without an index by topic and status each such read walked every task of
-- the topic: 135 to 207 ms at 100,000 tasks (inventory V-PR2190-b). With `task_topic_status` each is a probe of the index,
-- and the next tasks of a step come in the index's order.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table while it reads it, and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one
-- statement at a time (`agent_hub.db.migrate`). A build that was interrupted leaves an invalid index and the version
-- unrecorded; the next run drops the index and builds it again. An index holds no data of its own: dropping one
-- removes no row (KONZEPT E-66).
--
-- The index also serves the job's round over every topic (`agent_hub.workflows.moves.reconcile`), which finds a
-- status no move names - for example of a task written under the previous `hub.task_workflow_status` that committed
-- after `20261223205700` recorded the moves - and the probe of a change of a topic's workflow (`moves.held`): one probe
-- per status the topic's tasks hold. This file holds index statements only (`agent_hub.db.migration_files`).
--
-- The index leads with the organization: a topic ref is unique only within its organization (ADR-906 section 1, "A
-- topic's identity", migration `20261223193552_topic_per_org`), and every read of it names the organization and the
-- topic, so a skip scan of one organization's statuses never steps through another organization's tasks of the same
-- ref.

DROP INDEX CONCURRENTLY IF EXISTS hub.task_topic_status;
CREATE INDEX CONCURRENTLY task_topic_status ON hub.task (org_id, topic_id, status_id, id) WHERE status_id IS NOT NULL;
