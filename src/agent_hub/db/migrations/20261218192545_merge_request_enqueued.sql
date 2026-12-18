-- 20261218192545_merge_request_enqueued: the time the executor put a merge request into its base's merge queue (ADR-1660 section 4)
-- requires: 20261218170000_merge_requests
--
-- A base that requires GitHub's merge queue (ADR-1471) refuses the direct merge; the executor then enqueues the pull
-- request with its pinned head, and GitHub merges it once the queue's check passed. `enqueued_at` keeps that it waits
-- there: no requeue (a freeze, a lease that ran out) clears it, so every later claim first reads whether GitHub merged
-- it, and every end other than `merged` first takes it out of the queue (`agent_hub.merging.executor`). Null for a
-- request that was never enqueued, or that left the queue again.
--
-- `merge_request_next` serves the executor's choice of the next request of a base (`executor._OLDEST`): the oldest
-- request that does not wait in the merge queue, else the enqueued one looked at longest ago. Additive: the previous
-- hub code neither reads nor writes the column.

ALTER TABLE hub.merge_request ADD COLUMN enqueued_at timestamptz;
CREATE INDEX merge_request_next ON hub.merge_request
  (org_id, repo, base, (enqueued_at IS NOT NULL), (CASE WHEN enqueued_at IS NULL THEN created_at ELSE updated_at END), id)
  WHERE state = 'queued';
