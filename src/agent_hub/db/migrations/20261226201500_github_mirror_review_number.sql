-- 20261226201500_github_mirror_review_number: the reviews and review threads of one pull request by its number (ADR-2032 S9b, S9c)
-- requires: 20261223234000_github_mirror_reviews
--
-- The reads of a session's operations (`agent_hub.ghmirror.sessionread`) ask for the reviews of one pull request and
-- for when its newest delivery arrived. Both tables hold few rows (110 reviews in production on 2026-12-26) and are
-- written by the projector alone, so the indexes are built at once.

CREATE INDEX gh_review_pull ON hub.gh_review (repository_id, number, owner);
CREATE INDEX gh_review_thread_pull ON hub.gh_review_thread (repository_id, number, owner);
