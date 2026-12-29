-- 20261229183000_merge_request_unconfirmed_at: when a merge request began to wait after a refusal that may hide a merge (ADR-1660 section 4)
-- requires: 20261229150000_admin_merge_request
--
-- A refusal of a merge request that may hide a merge - an earlier write of it may still have merged, or GitHub's
-- queue no longer held an enqueue whose answer was unclear - is never recorded: the request waits `queued` with
-- `merge_unconfirmed` for the hub's own facts, and after ten minutes without them it ends `failed`
-- (`agent_hub.merging.executor`). `unconfirmed_at` keeps when that wait began: set once, never cleared, and moved by no
-- claim, no lease that runs out and no restart, so the ten minutes count from the refusal (Review 2 of #4332 at
-- ac68ad7f). Null for a request that never waited so; one that waited from before this migration counts from its last
-- change.
--
-- Additive: the previous hub code neither reads nor writes the column. No index: the executor reads it by the primary
-- key alone.

ALTER TABLE hub.merge_request ADD COLUMN unconfirmed_at timestamptz;
