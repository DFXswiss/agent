-- 20261231150000_created_pulls_follow_up: the closed pull requests the platform created that may be reopened, and a repository without a reader (ADR-4675)
-- requires: 20261231064500_created_pulls
--
-- `covered_pull_reopened` serves the reader's question which closed pull request the platform created ended lately and
-- may be open again (`agent_hub.pulls.covered.created.REOPENED`). It holds the closed ones alone: GitHub reopens no
-- merged pull request.
--
-- `covered_repo.read_failure` takes one more value, `not_configured`: the organization has an installation of the GitHub
-- App of its own and this hub has no reader for it, which is something else than a repository without an installation.
-- Written by the job `pulls.covered_created`.
--
-- Additive: the constraint only becomes wider, no row is deleted or changed, and the previous hub code runs on this
-- schema unchanged (E-66); it answers a repository with the new value as one whose reading fails.

CREATE INDEX covered_pull_reopened ON hub.covered_pull (org_id, closed_at) WHERE platform AND state = 'closed';

ALTER TABLE hub.covered_repo
  DROP CONSTRAINT covered_repo_read_failure_check,
  ADD CONSTRAINT covered_repo_read_failure_check CHECK (read_failure IN ('unauthorized', 'forbidden', 'not_found',
    'rate_limited', 'unavailable', 'timeout', 'unreachable', 'invalid_answer', 'refused', 'not_configured'));
