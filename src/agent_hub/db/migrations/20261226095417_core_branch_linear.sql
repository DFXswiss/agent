-- 20261226095417_core_branch_linear: since when a listed branch only moved by delivered pushes that were not forced (ADR-1661)
-- requires: 20261214110324_core_pulls
--
-- A fork's workflow run mostly names no pull request, so the approval of a held one (`agent_hub.prflow.runs`) needs the
-- proof that the base was not rewritten after the run was made. GitHub's `push` deliveries carry it: `forced`, `before`
-- and `after`. The hand-off (`agent_hub.pulls.handoff`) keeps the head the newest delivered push left (`pushed_sha`) and
-- since when every push started exactly where the one before it ended and was not forced (`linear_since`). A forced
-- push, a deleted branch, a lost delivery or one out of order breaks the chain, and `linear_since` starts again at the
-- hub's time of that delivery.
--
-- Additive: both NULL until the first push to the branch is handed over; NULL proves nothing.

ALTER TABLE hub.core_branch ADD COLUMN pushed_sha text CHECK (pushed_sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$');
ALTER TABLE hub.core_branch ADD COLUMN linear_since timestamptz;
