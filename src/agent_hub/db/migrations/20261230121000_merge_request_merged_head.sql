-- 20261230121000_merge_request_merged_head: the merged requests of a pull request by their head (ADR-1660 section 4, ADR-1191)
-- requires: 20261218170000_merge_requests
-- transaction: none
--
-- A person's own act on a release (`agent_hub.merging.requests._insert`) reads the record of the merge of the pull
-- request at its head after it locked the live request (`requests._MERGED_AT`): a settlement may have committed it
-- while the act waited. Before, that read went through `merge_request_newest` over every request of the pull request,
-- so a pull request with a thousand requests read them all on every rollout (follow-up of #4452, point 5 of the second
-- analysis). This partial index holds the merged requests alone, by organization, repository, number and head.
--
-- Not unique: the decision of the follow-up of #4452 (ADR-1660 section 4, note 15) keeps one record per merge by the
-- lock order of `requests._insert`, and the old rows of develop may hold two records of one merge, which a unique
-- index would refuse to build.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of a table while it reads it and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).
-- Additive: the previous hub code neither reads nor needs it.

DROP INDEX CONCURRENTLY IF EXISTS hub.merge_request_merged_head;
CREATE INDEX CONCURRENTLY merge_request_merged_head ON hub.merge_request (org_id, repo, number, head_sha)
  WHERE state = 'merged';
