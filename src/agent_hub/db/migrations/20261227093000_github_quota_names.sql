-- 20261227093000_github_quota_names: the login of a GitHub account by its number, for the names of the GitHub quota over time (ADR-1914)
-- requires: 20261222201947_github_mirror
--
-- `GET /v1/platform/github-quota` (`agent_hub.github_budgets.quota.LOGINS`) names an account by the author of its newest
-- pull request; without the index each account read every pull request of the mirror. The table holds a few thousand
-- rows and is written by the projector alone, so the index is built at once.

CREATE INDEX gh_pull_author ON hub.gh_pull (author_id, id DESC);
