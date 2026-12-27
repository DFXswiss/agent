-- 20261226102800_github_app_further_installations: the further installations of its GitHub App an organization names for other GitHub accounts
-- requires: 20261219114809_github_app_installation
--
-- An organization of the platform may keep repositories on more than one GitHub account (ADR-2842). Its company record
-- names one GitHub App and the installation the hub acts with (`installation_id`, `account_id`); an active admin of the
-- organization now also names further installations of that same App on other accounts, a list of objects of the two
-- numbers `installation_id` and `account_id`, sorted by the hub. The hub's provider of the one App checks each of them
-- at GitHub in the background and acts through it only for the repositories of its account.
--
-- The list belongs to the App of its row like the choice: a record version that names another App empties it
-- (`agent_hub.credentials.records`). Overwritten values are kept by the row's history (`hub.keep_row()`, rule E-66).
-- Nothing changes for anybody by the migration: every row starts with an empty list.

ALTER TABLE hub.github_app ADD COLUMN further_installations jsonb NOT NULL DEFAULT '[]'
  CHECK (CASE WHEN jsonb_typeof(further_installations) = 'array'
              THEN jsonb_array_length(further_installations) <= 4 ELSE false END);
ALTER TABLE hub.github_app ADD CONSTRAINT github_app_further_needs_choice
  CHECK (installation_id IS NOT NULL OR further_installations = '[]');
