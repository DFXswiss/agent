-- 20261224090003_ci_start_newest: the index of the newest CI starts of a pull request takes a name without the word pull (tests/platform/hub/test_schema.py, the rule against a pull request table)
-- requires: 20261223180000_ci_start
--
-- `20261223180000_ci_start` named the index on (wg_id, repo, number, created_at DESC, id DESC) `ci_start_pull`, which
-- the name rule of the schema test refuses. The merged migration stays as it is; this one renames the index in place.
-- Columns, order and use stay the same: the reads of the newest starts of a pull request keep the same plan. No code
-- names the index, so the previous hub code starts and reads as before.

ALTER INDEX hub.ci_start_pull RENAME TO ci_start_newest;
