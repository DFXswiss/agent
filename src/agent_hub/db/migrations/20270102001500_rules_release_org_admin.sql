-- 20270102001500_rules_release_org_admin: a release of rules documents that rests on the role in the organization on the platform names no GitHub account (ADR-4767, addendum of 2027-01-02)
-- requires: 20261231140500_rules_release
-- requires: 20261222193000_pr_link_pull
--
-- An active admin of the organization a repository belongs to releases a pull request that changes its rules documents
-- without a GitHub account. Such a row of `hub.rules_release` has neither `account_id` nor `role_read_at`; every other
-- row has both, as before. It counts while the person is an active admin of the organization and the organization's own
-- installation reaches the repository (`hub.org_member`, `hub.installation_reach`;
-- `agent_hub.automerge.rulesrelease.by_org_admin`).
--
-- The unique constraint of 20261231140500_rules_release stays for the rows with an account; it tells no two rows without
-- one apart, so a partial unique index keeps those to one per person and head.
--
-- Additive: no row changes. The previous hub code writes only rows with an account, and it joins the account's right, so
-- it counts no row without one: beside this version or after a rollback it holds such a pull request.
-- 20270101060050_rules_release_lock_order locks the table together with those the other pending migrations change.

ALTER TABLE hub.rules_release
  ALTER COLUMN account_id DROP NOT NULL,
  ALTER COLUMN role_read_at DROP NOT NULL,
  ADD CONSTRAINT rules_release_basis CHECK ((account_id IS NULL) = (role_read_at IS NULL));

CREATE UNIQUE INDEX rules_release_org_admin ON hub.rules_release (repo_id, number, head_sha, person_id)
  WHERE account_id IS NULL;
