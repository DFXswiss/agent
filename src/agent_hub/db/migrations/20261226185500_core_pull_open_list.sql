-- 20261226185500_core_pull_open_list: a partial index of the open core pull requests for the filters of their list and its count, so neither reads the rows of the others
-- transaction: none
-- requires: 20261214231556_core_pull_claimed
--
-- The list of the open pull requests and its count (`agent_hub.pulls.read.pulls`, `GET /v1/orgs/{{org}}/pulls`) read
-- the row of every open pull request to find those of an author or a merge state and to count them: 233 to 721 ms from
-- a cold disk for 10,000 of them (docs/platform/hub-call-inventory/V37.md). The index holds every filtered column, the
-- ID the caller's ignored ones are asked by, and the claim and the title of `task=none` as key columns, as those of
-- `20261226162500_core_pull_ended_list` do for the ended ones: PostgreSQL compares them within the index and reads the
-- row of a match only, also on a page the visibility map does not mark.
--
-- The class comes right after the repository, so the filter by class reads its own range only. `core_pull_open_counts`
-- stays: the summary counts every open pull request over that smaller index.
-- Additive: the previous hub code ignores it.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.core_pull_open_list;
CREATE INDEX CONCURRENTLY core_pull_open_list ON hub.core_pull
  (repo_id DESC, class, number DESC, release, author, mergeable, merge_ready, claimed, id, title)
  WHERE state = 'open';
