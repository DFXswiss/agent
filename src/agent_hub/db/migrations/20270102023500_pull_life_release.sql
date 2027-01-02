-- 20270102023500_pull_life_release: Which of the pull requests the course counts from are releases of the flow
-- requires: 20261231104300_pull_course
-- requires: 20270101060002_pull_life_lock_order
--
-- A release pull request of the flow (`develop` into `staging`, `staging` into `main`, `develop` into `main` or `master`)
-- is no open pull request in any count, and the chart over time counts its past by the same rule (ADR-1516 section 18).
--
-- `pull_life.release`: whether the pull request is one. Where the hub keeps the pull request itself (`core_pull`,
-- `covered_pull`) the branches of that row decide; this column says it of one that ended before the hub kept its
-- repository, which GitHub alone names.
--
-- Null: nobody said it yet, as in every row from before this migration and in each one the previous hub code writes. Such
-- a row counts as before until the job `pulls.lives` read its repository again, which the next count asks for at once.
--
-- Back-fill: none here, for that reason. The previous hub code runs on this schema unchanged: it neither reads nor writes
-- the column, which needs no default. Adding a nullable column rewrites no row.

ALTER TABLE hub.pull_life ADD COLUMN release boolean;
