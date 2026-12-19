-- 20261219114811_github_app_installation: the installation an organization chose for the GitHub App of its company record
-- requires: 0080_github_app
--
-- Access to a repository is a decision of the organization (ADR-1759 section 1, the owner's decision of 2026-12-19).
-- The organization's company record names its GitHub App (`hub.github_app`, ADR-681); the organization now also
-- chooses which installation of that App, on which GitHub account, the hub acts with: `installation_id` and the
-- `account_id` of the account the installation is on, set together by an active admin of the organization
-- (`PUT /v1/github-identities/{id}/installation`). The hub's provider of the one App (`agent_hub.dfx_app`) mints a token
-- only while the organization's binding names exactly the installation it is configured with and GitHub names that
-- installation on exactly that account; the operator's setting alone never chooses or switches the account.
--
-- The binding belongs to the App of its row: a record version that names another App clears it, one without an App
-- removes the row with it (`agent_hub.credentials.records`). Overwritten values are kept by the row's history
-- (`hub.keep_row()`, rule E-66). Nothing changes for anybody by the migration: every row starts unbound, and an
-- unbound organization gets no token.

ALTER TABLE hub.github_app ADD COLUMN installation_id bigint NULL CHECK (installation_id > 0);
ALTER TABLE hub.github_app ADD COLUMN account_id bigint NULL CHECK (account_id > 0);
ALTER TABLE hub.github_app ADD CONSTRAINT github_app_installation_pair
  CHECK ((installation_id IS NULL) = (account_id IS NULL));
