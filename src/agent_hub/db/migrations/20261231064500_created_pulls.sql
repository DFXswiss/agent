-- 20261231064500_created_pulls: The hub keeps the state of every pull request the platform created, in every repository (ADR-4675)
-- requires: 20261231013000_covered_follow_up
--
-- `covered_pull.platform`: the platform created this pull request or took it over when it created it
-- (`hub.pr_involvement.role` `created` or `adopted`). Such a row is shown whatever the hub can read of its repository.
-- Written by the job `pulls.covered_created` (`agent_hub.pulls.covered.created`), which takes in the pull requests from
-- before this migration as well, and never taken back.
--
-- `covered_repo.only_created`: no owner webhook covers the repository. The hub keeps only the pull requests of it that
-- the platform created and never lists the others.
--
-- `covered_pull_platform` serves the open ones of an organization. The index of the job's walk is built on its own
-- (`20261231064600_pr_involvement_created`).
--
-- Additive: both columns have a default, the previous hub code neither reads nor writes them, and it runs on this schema
-- unchanged. No row is deleted and no value is overwritten by the migration (E-66).

ALTER TABLE hub.covered_repo
  ADD COLUMN only_created boolean NOT NULL DEFAULT false;

ALTER TABLE hub.covered_pull
  ADD COLUMN platform boolean NOT NULL DEFAULT false;

CREATE INDEX covered_pull_platform ON hub.covered_pull (org_id, repo_id, number) WHERE platform AND state = 'open';