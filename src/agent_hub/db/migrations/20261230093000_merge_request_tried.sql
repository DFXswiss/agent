-- 20261230093000_merge_request_tried: the queued merge requests an earlier write of which may have merged (ADR-1660 section 4, ADR-1191)
-- requires: 20261218170000_merge_requests
-- requires: 20261219035921_merge_request_enqueued
-- requires: 20261228123000_person_acts
-- transaction: none
--
-- A queued request of the merge executor with an attempt - a lease taken back after its worker stopped, an unclear
-- answer, a read of GitHub that failed - may hide a merge GitHub made before the worker recorded it. Every pass of the
-- executor ends such a request `merged` where the hub's own facts prove that merge at its pinned head, also while no
-- writer is available (`agent_hub.merging.executor._settle_tried`; follow-up of #4452, point 2): before, it waited
-- for a writer for ever. Its window (`_TRIED_AFTER`) carries the predicate of this index word for word
-- (`executor.TRIED`) and reads it in the index's order (`created_at`, `id`) from where the last pass stopped, at most
-- `TRIED_WINDOW` rows, so a pass reads a bounded number of these requests however many wait without proof, and never
-- the ordinary backlog of the queue, which `merge_request_queued` and `merge_request_next` hold (follow-up of #4452,
-- point 5 of the second analysis).
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of a table while it reads it and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).
-- Additive: the previous hub code neither reads nor needs it.

DROP INDEX CONCURRENTLY IF EXISTS hub.merge_request_tried;
CREATE INDEX CONCURRENTLY merge_request_tried ON hub.merge_request (created_at, id)
  WHERE state = 'queued' AND attempts > 0 AND enqueued_at IS NULL AND person_act IS NULL;
