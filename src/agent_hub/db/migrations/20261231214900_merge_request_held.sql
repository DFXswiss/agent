-- 20261231214900_merge_request_held: the ordered merges refused only because the merge constraints were not current (ADR-1660, ADR-1191)
-- requires: 20261231214800_merge_constraints_state
-- transaction: none
--
-- A publication that makes a workgroup's merge constraints current takes up again the merges people ordered that were
-- refused for nothing else since they stopped being current (`agent_hub.merging.resume`). This partial index holds
-- exactly those refusals, by workgroup and end, so a pass reads one page of them and never the workgroup's other
-- requests. The predicate is word for word `resume.HELD`.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of a table while it reads it and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).
-- Additive: the previous hub code neither reads nor needs it.

DROP INDEX CONCURRENTLY IF EXISTS hub.merge_request_held;
CREATE INDEX CONCURRENTLY merge_request_held ON hub.merge_request (wg_id, ended_at, id)
  WHERE state = 'refused' AND origin = 'api' AND reason = 'assessment_failed' AND cardinality(blockers) = 2
    AND blockers[1] = 'merge_criteria'
    AND blockers[2] IN ('merge_criteria_stale', 'merge_criteria_disputed', 'merge_criteria_unpublished');
