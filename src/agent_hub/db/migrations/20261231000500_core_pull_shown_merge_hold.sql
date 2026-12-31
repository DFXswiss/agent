-- 20261231000500_core_pull_shown_merge_hold: what holds a pull request whose reviews, checks and merge state are clean, stored beside its state
-- requires: 20261230120622_covered_pulls
--
-- The page "Pull Requests" called a pull request ready to merge while the hub's merge decision held it (ADR-1869 section
-- 7). `merge_hold` is the condition that holds it, as the tree of the merge conditions names it: `kind` and `found` with
-- its `code` and `values`; null for a pull request nothing holds and for one whose own state says why it waits. Codes,
-- numbers and branch names only.
--
-- `covered_pull_shown` is `core_pull_shown` column for column, and one statement writes both. The hub decides no merge of
-- a covered repository, so its `merge_hold` is null.
--
-- No back-fill: the job `coordinator.next_steps` writes every open pull request again within seconds after the start.
-- The previous hub code runs on this schema unchanged: it writes the state alone, and a read answers the hold only
-- beside the state `waiting`.

ALTER TABLE hub.core_pull_shown ADD COLUMN merge_hold jsonb;
ALTER TABLE hub.covered_pull_shown ADD COLUMN merge_hold jsonb;
