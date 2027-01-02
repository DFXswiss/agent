-- 20270101183100_core_pull_facts_merge: index of the kept facts by GitHub's merge commit, for a check delivered for it
-- transaction: none
-- requires: 20261215213012_core_pull_facts
--
-- A check of GitHub's merge commit of a pull request can hold or free its merge, and the commit is the head of no pull
-- request. The hand-off of a delivery asks for every check whose merge commit it belongs to (`agent_hub.pulls.handoff`,
-- `MERGED_BY`), so the change reaches the facts and the pages by its event (KONZEPT E-105). Through this partial index it
-- reads the rows of the one commit.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.core_pull_facts and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).
--
-- The previous hub code runs on this schema unchanged: it never names the index.

DROP INDEX CONCURRENTLY IF EXISTS hub.core_pull_facts_merge;
CREATE INDEX CONCURRENTLY core_pull_facts_merge ON hub.core_pull_facts (repo_id, merge_sha) WHERE merge_sha IS NOT NULL;
