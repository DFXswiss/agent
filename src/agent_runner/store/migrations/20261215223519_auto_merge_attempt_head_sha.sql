-- 20261215223519_auto_merge_attempt_head_sha: an auto-merge attempt keeps the head the hub ordered it for in the clear (ADR-1316 P5)
-- requires: 20261215135430_auto_merge_attempt_unclear
--
-- The hub builds the facts of auto-merge itself (ADR-1316 P5), and the device reads none any more: an order names the
-- head in the clear (`head_sha`), which the device checks under the merge lock right before the merge call. A row
-- without an outcome (the daemon stopped in its merge call, or the call's answer was lost) is settled `merged` only by
-- a merge of exactly that head (`github.automerge.merged_now`). Null for a row written before this column; such a row
-- is settled by its `head_key` as before only while the order still names it, else it is never settled `merged`.
ALTER TABLE runner.auto_merge_attempt ADD COLUMN head_sha text CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$');
