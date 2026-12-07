-- 0079_github_app: the public part of a company record that holds a GitHub App (ADR-681; 02-data-model.md section 2.7).
--
-- `github_app` keeps, next to the metadata of a company record (a `github` record owned by an organization), the App ID
-- and the slug of the GitHub App the sealed record holds, so that the CLI and the web can name the kind and the slug of
-- a company account they cannot open. An admin of the owning organization writes the row with the record's `PUT`; a
-- later version without `app` removes it, and the row goes away with its record. A record of a person or of a private
-- organization never gets a row (the hub code refuses them). The private key, a JWT or a token never reach the hub.
--
-- Nothing changes for anybody by the migration: no record holds the App form before it.

CREATE TABLE hub.github_app (
  identity_id uuid        PRIMARY KEY REFERENCES hub.credential (id) ON DELETE CASCADE,
  app_id      bigint      NOT NULL CHECK (app_id > 0),
  slug        text        NOT NULL CHECK (slug ~ '^[a-z0-9][a-z0-9-]{{0,33}}$'),
  set_by      uuid        NOT NULL,
  set_at      timestamptz NOT NULL
);

REVOKE ALL ON hub.github_app FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.github_app TO {writer};
