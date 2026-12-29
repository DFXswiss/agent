-- 20261229174114_owner_head_live_requests: a request GitHub's merge queue held and that a crash left running asks the owner's authority again (ADR-695, Review 2 of #4403)
-- requires: 20261229142415_owner_head_write_repairs
--
-- `20261229142415_owner_head_write_repairs` marked `owner_exempt` only on a request still `queued` in GitHub's merge
-- queue. The executor makes such a request `running` for a moment before it takes it out of the queue or settles it
-- (`agent_hub.merging.executor._take`), and a crash there leaves it `running` with the column's default false; the
-- lease's end puts it back to `queued` and keeps `enqueued_at` and that false, so no look asked the merge owner's
-- authority again. Each live request (`queued` or `running`) enqueued before `20261229120000_owner_head_writes` was
-- applied takes true now, whichever state it is in and whether or not the repair before ran already: true only makes
-- each look ask `owners.holds` (`_owner_gone`), and a request the authority does not hold leaves the queue once and is
-- assessed again under the rules of everybody else, whose assessment writes the column anew. It grants no exemption:
-- the assessment alone lifts one (`Assessment.owned`). A request enqueued after that migration carries what its own
-- assessment wrote and stays as it is; an ended one is never looked at again.

UPDATE hub.merge_request SET owner_exempt = true
WHERE state IN ('queued', 'running') AND enqueued_at IS NOT NULL AND NOT owner_exempt
  AND enqueued_at < (SELECT applied_at FROM hub.schema_version WHERE version = 20261229120000);
