-- 20270101172000_core_repo_worked: when a pass last worked out every open pull request of a core repository (#5163)
-- requires: 20261229140500_pull_figures
--
-- One row per listed core repository of which a pass of the job `coordinator.next_steps`, on any hub of the
-- deployment, worked out every open pull request it listed; `worked_at` is the end of the newest such pass, only moved
-- forward. The settlement after a save of the overview setting (`agent_hub.coordinator.nextstore.settle_saved`) reads it
-- for a repository the organization's row of `hub.core_pull_counted` has no current count of, for example at the first
-- save of a setting, so the saved setting shows its counts at once and without a memory of one hub process
-- (CONTRIBUTING E-105, Review 1 of #5163). A repository without a row had no such pass yet.
--
-- Additive: the hub of before neither reads nor writes it. Derived, no history: a restored hub's next pass writes it.

CREATE TABLE hub.core_repo_worked (
  repo_id   uuid        PRIMARY KEY REFERENCES hub.core_repo (id),
  org_id    uuid        NOT NULL,
  worked_at timestamptz NOT NULL
);

REVOKE ALL ON hub.core_repo_worked FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_repo_worked TO {writer};
