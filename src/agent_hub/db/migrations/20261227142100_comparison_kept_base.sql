-- 20261227142100_comparison_kept_base: the tip of a base branch that GitHub's history shows unchanged (ADR-3099)
-- requires: 20261226150000_review_carry
--
-- `hub.pull_record_comparison.kept_base` is the newest commit of the base branch the comparison of the head read, set only
-- when GitHub's own history of the pull request was read after it and names no other base branch, forced push or deletion
-- of it. The reduced review of a conflict resolution needs that commit (`agent_hub.coordinator.basehold`). A row stored
-- before this migration has none: its `own_change` was stored without that read, so it proves nothing and its head gets
-- the full review.
--
-- Additive: the column is empty by default, so the previous hub code still inserts its rows, and they prove nothing
-- either.

ALTER TABLE hub.pull_record_comparison ADD COLUMN kept_base text NULL
  CONSTRAINT pull_record_comparison_kept_base CHECK (kept_base ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$');
