-- 20261230155500_measuring_refresh: what a refresh of a measuring run's pull request left open (ADR-2852)
-- requires: 20261226105500_measuring_runs
--
-- The hub writes the commit of a finished run anew when its open pull request is in conflict. `follows_sha` is the head
-- of the branch that newer commit (`commit_sha`) follows: a pass that broke off before the branch moved leaves it as the
-- head, and the hub knows it as its own by this column, without asking GitHub. `text_base` is the head of develop the
-- newer commit was written on, as long as the text of the pull request does not say what that commit holds: a pass that
-- broke off after the branch moved is finished for exactly that pull request and commit.
--
-- Additive: both columns are empty for the rows there are, and the previous hub code still writes its rows.

ALTER TABLE hub.measuring_run
  ADD COLUMN follows_sha text CHECK (follows_sha ~ '^[0-9a-f]{{40}}$'),
  ADD COLUMN text_base   text CHECK (text_base ~ '^[0-9a-f]{{40}}$'),
  ADD CONSTRAINT measuring_run_refreshed CHECK (text_base IS NULL OR num_nonnulls(commit_sha, follows_sha, number) = 3);
