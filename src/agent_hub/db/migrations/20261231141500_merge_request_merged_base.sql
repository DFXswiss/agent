-- 20261231141500_merge_request_merged_base: the newest merge of the hub into a base (ADR-1660 section 4, ADR-1191)
-- requires: 20261231040500_base_take
-- transaction: none
--
-- Right before the hub merges a finished pull request, or takes the base into it, it asks when it last merged into that
-- base itself (`agent_hub.merging.basetake._STATE`): a state of the base read before that merge is old. This partial
-- index holds the merged requests alone, by organization, repository, base and the time they ended, so the read is one
-- entry of it however many requests a base has.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of a table while it reads it and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).
-- Additive: the previous hub code neither reads nor needs it.

DROP INDEX CONCURRENTLY IF EXISTS hub.merge_request_merged_base;
CREATE INDEX CONCURRENTLY merge_request_merged_base ON hub.merge_request (org_id, repo, base, ended_at DESC)
  WHERE state = 'merged';
