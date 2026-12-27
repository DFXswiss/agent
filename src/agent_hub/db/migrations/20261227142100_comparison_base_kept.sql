-- 20261227142100_comparison_base_kept: whether a comparison read that the base branch was never changed or rewritten (ADR-3099)
-- requires: 20261226150000_review_carry
--
-- `hub.pull_record_comparison.base_kept` is true when GitHub's own history of the pull request was read after both heads
-- and names no other base branch, forced push or deletion of it. The reduced review of a conflict resolution needs that
-- answer (`agent_hub.coordinator.basehold`). A row stored before this migration never says so: its `own_change` was
-- stored without that read, so it proves nothing and its head gets the full review.
--
-- Additive: the column has a default, so the previous hub code still inserts its rows, and they prove nothing either.

ALTER TABLE hub.pull_record_comparison ADD COLUMN base_kept boolean NOT NULL DEFAULT false;
