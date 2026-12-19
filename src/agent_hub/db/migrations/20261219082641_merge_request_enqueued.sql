-- 20261219082641_merge_request_enqueued: the time the executor put a merge request into its base's merge queue (ADR-1660 section 4)
-- requires: 20261218170000_merge_requests
--
-- A base that requires GitHub's merge queue (ADR-1471) refuses the direct merge; the executor then enqueues the pull
-- request with its pinned head, and GitHub merges it once the queue's check passed. `enqueued_at` keeps that it waits
-- there: no requeue (a freeze, a lease that ran out) clears it, so every later look first reads whether GitHub merged
-- it, and every end other than `merged` first takes it out of the queue (`agent_hub.merging.executor`). Null for a
-- request that was never enqueued, or that left the queue again.
--
-- `looked_at` is the time of the executor's last look at an enqueued request; a look claims nothing and moves only it,
-- so it is a bump column of the row history: waiting in the merge queue keeps no version per look (rule E-66).
--
-- `merge_request_next` serves the executor's choice of the next request of a base (`executor._OLDEST`): the oldest
-- request that does not wait in the merge queue, else the enqueued one looked at longest ago. Additive: the previous
-- hub code neither reads nor writes the columns.

ALTER TABLE hub.merge_request ADD COLUMN enqueued_at timestamptz;
ALTER TABLE hub.merge_request ADD COLUMN looked_at timestamptz;
CREATE INDEX merge_request_next ON hub.merge_request
  (org_id, repo, base, (enqueued_at IS NOT NULL), (CASE WHEN enqueued_at IS NULL THEN created_at ELSE looked_at END), id)
  WHERE state = 'queued';

DROP TRIGGER merge_request_history ON hub.merge_request;
CREATE TRIGGER merge_request_history AFTER UPDATE OR DELETE ON hub.merge_request
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'id', '', '', '', 'looked_at');
