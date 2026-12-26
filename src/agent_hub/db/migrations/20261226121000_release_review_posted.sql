-- 20261226121000_release_review_posted: when the result of a review of a release was written on its head at GitHub
-- requires: 20261226105959_release_review_run
--
-- The job `release.records` (`agent_hub.release.record_status`) writes the result of each finished review of a release
-- as one commit status on the reviewed head, where the release gate of the repository reads it. `posted_at` is the time
-- of the pass in which GitHub took it; NULL while it was not written, so a result GitHub did not take is written later,
-- also after a restart of the hub.
--
-- The rows to write are found from the few open release pull requests (`core_pull_open_release`) through
-- `release_review_run_newest`, so no index is new. The history keeps the row of before, as for every change of it.
-- The previous hub code neither reads nor writes the column.

ALTER TABLE hub.release_review_run
  ADD COLUMN posted_at timestamptz NULL,
  ADD CONSTRAINT release_review_run_posted CHECK (posted_at IS NULL OR record_id IS NOT NULL);
