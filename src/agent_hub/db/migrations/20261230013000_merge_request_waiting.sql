-- 20261230013000_merge_request_waiting: the merge requests that wait for the hub's facts after a refusal that may hide a merge (ADR-1660 section 4, ADR-1191)
-- requires: 20261218170000_merge_requests
-- requires: 20261219035921_merge_request_enqueued
-- requires: 20261228123000_person_acts
-- transaction: none
--
-- A merge request whose refusal may hide a merge waits `queued` with `merge_unconfirmed` or
-- `merge_unconfirmed_workflows` until the hub's own facts settle it, a cancel marked or not. Every pass of the merge
-- executor settles these requests, also while their organization is frozen or no writer is available
-- (`agent_hub.merging.executor._settle_waiting`). Its two statements (`_WAITING_BASES`, `_OLDEST_WAITING`) carry the
-- predicate of this index word for word (`executor.WAITING`), so they read the waiting requests alone: their cost
-- follows the number of waiting requests - each ends within ten minutes -, never the ordinary backlog of the queue,
-- which `merge_request_queued` and `merge_request_next` hold (Review 2 of #4445 at 3f45d4e5, finding 1).
--
-- The index names no column a look of the executor changes (`looked_at`, a bump column of the row history), so such a
-- look stays an update within its page (HOT) and writes no entry into an index.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of a table while it reads it and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).
-- Additive: the previous hub code neither reads nor needs it.

DROP INDEX CONCURRENTLY IF EXISTS hub.merge_request_waiting;
CREATE INDEX CONCURRENTLY merge_request_waiting ON hub.merge_request (org_id, repo, base, created_at, id)
  WHERE state = 'queued' AND enqueued_at IS NULL AND person_act IS NULL
  AND reason IN ('merge_unconfirmed', 'merge_unconfirmed_workflows');
