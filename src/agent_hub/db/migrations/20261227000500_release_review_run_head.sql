-- 20261227000500_release_review_run_head: the finished reviews of a release by the commit they are of
-- requires: 20261226105959_release_review_run
--
-- GitHub keeps a commit status per commit, not per pull request. The job `release.records`
-- (`agent_hub.release.record_status`) therefore writes the finished review that decides for the head of an open
-- release pull request, whichever pull request it was started from; `release_review_run_newest` holds the reviews by
-- pull request and start. This index holds the finished ones by repository, commit and type, the deciding one first.
-- Reviews of two pull requests can overlap: a failed one counts from its result (`updated_at`), a passed one from its
-- start (`created_at`), so a pass decides only when no review of the commit failed after it was started.
--
-- The table holds only the few reviews people start, so the build is over at once and needs no build outside the
-- transaction. The previous hub code reads as before.

CREATE INDEX release_review_run_head ON hub.release_review_run (repo_id, head_sha, type,
    (CASE WHEN state = 'failed' THEN updated_at ELSE created_at END) DESC, state, task_id DESC)
  WHERE state IN ('passed', 'failed');
