-- 20261224022723_topic_per_org_indexes: the indexes of a topic's tasks by organization, built concurrently
-- requires: 20261223193552_topic_per_org
-- transaction: none
--
-- A topic ref is unique only within its organization (ADR-906 section 1, "A topic's identity"), so a board reads the
-- tasks of its topic in its own organization (`agent_hub.boards.view`). These indexes lead with the organization:
-- - `task_org_topic_status` holds a topic's tasks by status ID, category and rank: the cards of a board's column and its
--   lanes read the topic's distinct status IDs by a skip scan of it and then the tasks of each status that stands in a
--   live column, and the tasks without a status ID by their category (`_cards`, `CARD_STATUSES`), instead of every task
--   of the topic with its status key evaluated per task; `wg_id`, which every one of those reads filters on, is kept in
--   the index;
-- - `task_org_topic_rank` holds a topic's tasks by rank: the view's walk of each column's first cards
--   (`_view_figures`) stops at its limit without passing the tasks of another organization's topic with the same ref,
--   which `task_topic_rank (topic_id, rank)` interleaves by rank.
-- Measured in M-PR2332 of the hub call inventory: over a topic of 100,000 tasks the count of a column's cards took 9 ms
-- with `task_org_topic_status` instead of 73 to 76 ms without it.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.task while it reads it and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`), as `20261216170512_sprint_task_indexes` does. An interrupted build leaves an invalid index
-- and the version unrecorded; the next run drops the index and builds it again. An index holds no data of its own:
-- dropping one removes no row (KONZEPT E-66). Only the routes of the feature `work_management` read by these indexes;
-- until they are built the board's reads run as they did before, along `task_topic_rank` and `task_wg_topic`.

DROP INDEX CONCURRENTLY IF EXISTS hub.task_org_topic_status;
CREATE INDEX CONCURRENTLY task_org_topic_status ON hub.task (org_id, topic_id, status_id, status, rank) INCLUDE (wg_id)
  WHERE topic_id IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.task_org_topic_rank;
CREATE INDEX CONCURRENTLY task_org_topic_rank ON hub.task (org_id, topic_id, rank) WHERE topic_id IS NOT NULL;
