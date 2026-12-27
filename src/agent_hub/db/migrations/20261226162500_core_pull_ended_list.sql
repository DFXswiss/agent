-- 20261226162500_core_pull_ended_list: partial indexes of the closed and merged core pull requests for the filters of their list, so a filter with few or no matches never walks a history that only grows
-- transaction: none
-- requires: 20261214231556_core_pull_claimed
--
-- The list of the merged or closed pull requests (`agent_hub.pulls.read.pulls`, `GET /v1/orgs/{{org}}/pulls` with
-- `state`) read the row of every ended pull request to find those of an author, a class or a merge state: 110 to 174 ms
-- in memory and up to 590 ms from a cold disk for 100,000 of them (docs/platform/hub-call-inventory/V37.md), and they
-- are kept for ever (KONZEPT E-66). Each index holds every filtered column and the ID as key columns, not in `INCLUDE`:
-- PostgreSQL then compares them within the index and reads the row of a match only, also on a page the visibility map
-- does not mark, and the count of a filter reads no row at all where the map marks the page.
--
-- - `core_pull_ended_list`: the order of the list, for a state with any filter that many match.
-- - `core_pull_ended_author`: those of one author, few or none among many; also with `task=none`, so with the claim and
--   the title that filter reads.
-- - `core_pull_ended_marked`: those with a class, a release or a merge state that few ended ones have.
-- - `core_pull_ended_unclaimed`: those no link claims for a task (`task=none`), with the title.
--
-- The numbers descend as the list does, so a page reads an index forwards and the disk reads ahead. An ended pull
-- request rarely changes, so the indexes cost one entry each when a pull request ends; an open one is in none.
-- Additive: the previous hub code ignores them.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.core_pull_ended_list;
CREATE INDEX CONCURRENTLY core_pull_ended_list ON hub.core_pull
  (repo_id DESC, state, number DESC, release, author, class, mergeable, merge_ready, id)
  WHERE state <> 'open';

DROP INDEX CONCURRENTLY IF EXISTS hub.core_pull_ended_author;
CREATE INDEX CONCURRENTLY core_pull_ended_author ON hub.core_pull
  (repo_id DESC, author, state, number DESC, release, class, mergeable, merge_ready, claimed, id, title)
  WHERE state <> 'open';

DROP INDEX CONCURRENTLY IF EXISTS hub.core_pull_ended_marked;
CREATE INDEX CONCURRENTLY core_pull_ended_marked ON hub.core_pull
  (repo_id DESC, class, state, number DESC, release, author, mergeable, merge_ready, id)
  WHERE state <> 'open' AND (class <> 'waiting' OR release OR mergeable = 'conflict' OR merge_ready);

DROP INDEX CONCURRENTLY IF EXISTS hub.core_pull_ended_unclaimed;
CREATE INDEX CONCURRENTLY core_pull_ended_unclaimed ON hub.core_pull
  (repo_id DESC, state, number DESC, release, author, class, mergeable, merge_ready, id, title)
  WHERE state <> 'open' AND NOT claimed;
