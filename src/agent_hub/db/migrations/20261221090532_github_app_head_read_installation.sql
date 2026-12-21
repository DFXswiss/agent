-- 20261221090532_github_app_head_read_installation: the one more installation of the same GitHub App an organization authorizes for the central builds' head read
-- requires: 20261219114809_github_app_installation
--
-- ADR-1778 section 9 (a proposal for the owner's review, default off behind the switch `head_read_installation`). The
-- organization's chosen installation of its company record's App (`installation_id`, `account_id`) stays exactly as it
-- is. An active admin of the organization may additionally name, on that record, one more installation of the same
-- App on another GitHub account (`PUT /v1/github-identities/{id}/head-read-installation`): the hub's provider of the
-- one App then verifies it in the background and reads through it nothing but the branch head of the central builds
-- (operation `heads.read`), for a repository the organization lists and GitHub reports for that installation.
--
-- Both columns are set together or neither. That they never name the provider's own installation or account is
-- checked by the route and again by the provider at each verification (`head_read_same_as_primary`), not by a
-- constraint here, so the organization's choice of its own installation (`PUT .../installation`) is never refused by
-- it. The pair belongs to the App of its row like the chosen installation: a record version that names another App
-- clears it, one without an App removes it with the row (`agent_hub.credentials.records`). Overwritten values are kept
-- by the row's history (`hub.keep_row()`, rule E-66). Nothing changes for anybody by the migration: every row starts
-- without one.

ALTER TABLE hub.github_app ADD COLUMN head_read_installation_id bigint NULL CHECK (head_read_installation_id > 0);
ALTER TABLE hub.github_app ADD COLUMN head_read_account_id bigint NULL CHECK (head_read_account_id > 0);
ALTER TABLE hub.github_app ADD CONSTRAINT github_app_head_read_pair
  CHECK ((head_read_installation_id IS NULL) = (head_read_account_id IS NULL));
