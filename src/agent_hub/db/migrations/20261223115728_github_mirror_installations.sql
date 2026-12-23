-- 20261223115728_github_mirror_installations: the installations and owners of the mirror and their comparison with the installation's read (ADR-2032 S5a)
-- requires: 20261221213000_github_delivery_raw
-- requires: 20261222181539_github_hook_kind
--
-- The first part of work package S5 of ADR-2032 (`agent_hub.ghinstall`, docs/platform/github-request-inventory.md
-- sections 4.1 and 8): GitHub's own facts of the installations of the platform's Apps, as the App's webhook delivers
-- them. While the switch `github_mirror_refs` of `src/agent_hub/features.json` is on, the job `ghinstall.pass` walks the
-- stored deliveries of the events `installation`, `installation_repositories`, `installation_target` and `repository`
-- in the order of `seq` from its own position and writes these tables, and compares the repositories of each
-- installation with the hub's existing read of the installation's repositories (every 300 seconds, ADR-1778). Nothing
-- reads these tables to decide anything yet: S2's binding of an `app` hook's installations stays as it is.
--
-- A fact is taken only from a delivery of an `app` hook of the same App (`hub.github_hook.kind`, `app_id`): GitHub
-- signs it with that App's webhook secret, and `installation` events reach only an App's webhook. Every row carries
-- `seq` (the stored delivery that wrote it; null for a row the installation's read wrote), `written_at` and `source`.
--
-- `gh_owner`: a GitHub account an installation belongs to (`installation.account`), renamed by `installation_target`.
-- `gh_installation`: one row per installation, its App, account, selection, permissions and events, suspended and
-- deleted (final; a new installation has a new ID). Its order is GitHub's `installation.updated_at`, a tie the later
-- delivery. `repos_known` says whether `gh_installation_repo` holds the whole set of its repositories: false after a
-- change of `repository_selection`, whose arrays GitHub leaves empty (cap 19 of the plan), or a `created` without a
-- list (`unknown_reason`), until the next read of the installation's repositories writes the set (`source` `read`).
-- `gh_installation_repo`: one row per installation and repository, `removed` set rather than deleted (E-66), in the
-- order of arrival; `installation` `created`, `installation_repositories`, and for an installation of every repository
-- (`repository_selection` `all`) the `repository` events of that installation write it.
-- `gh_installation_position`: the walk's one position, seeded at 0.
--
-- The partial index `github_delivery_raw_installations` serves the walk's one read of its next delivery, so it reads
-- no row of another event. Building it holds the inserts into `hub.github_delivery_raw` for the time of one pass over
-- the table's rows (their bodies are stored apart); the webhook route then waits, within GitHub's 10 seconds.
--
-- The previous hub code never reads these tables; this migration changes no existing table but adds that index.

CREATE TABLE hub.gh_owner (
  id          bigint      PRIMARY KEY CHECK (id > 0),
  login       text        NOT NULL CHECK (login ~ '^[a-z0-9][a-z0-9-]{0,38}$'),
  kind        text        NOT NULL CHECK (kind IN ('organization', 'user', 'enterprise')),
  seq         bigint      CHECK (seq > 0),
  written_at  timestamptz NOT NULL,
  source      text        NOT NULL CHECK (source IN ('delivery', 'import', 'read')),
  CHECK ((source = 'delivery') = (seq IS NOT NULL))
);

CREATE TABLE hub.gh_installation (
  id                    bigint      PRIMARY KEY CHECK (id > 0),
  app_id                bigint      NOT NULL CHECK (app_id > 0),
  -- the account and what GitHub says of the installation: null for a row only the read wrote, which names none of it
  account_id            bigint      CHECK (account_id > 0),
  account_login         text        CHECK (account_login ~ '^[a-z0-9][a-z0-9-]{0,38}$'),
  target_type           text        CHECK (target_type IN ('organization', 'user', 'enterprise')),
  repository_selection  text        CHECK (repository_selection IN ('all', 'selected')),
  -- `<permission>:<level>` and the event names, sorted
  permissions           text[]      NOT NULL,
  events                text[]      NOT NULL,
  suspended             boolean     NOT NULL DEFAULT false,
  deleted               boolean     NOT NULL DEFAULT false,
  repos_known           boolean     NOT NULL,
  unknown_reason        text        CHECK (unknown_reason IN ('selection', 'listing')),
  as_of                 timestamptz NOT NULL,
  seq                   bigint      CHECK (seq > 0),
  written_at            timestamptz NOT NULL,
  source                text        NOT NULL CHECK (source IN ('delivery', 'import', 'read')),
  CHECK ((source = 'delivery') = (seq IS NOT NULL)),
  CHECK (repos_known = (unknown_reason IS NULL))
);

CREATE TABLE hub.gh_installation_repo (
  installation_id  bigint      NOT NULL CHECK (installation_id > 0),
  repository_id    bigint      NOT NULL CHECK (repository_id > 0),
  full_name        text        NOT NULL CHECK (full_name ~ '^[a-z0-9][a-z0-9-]{0,38}/[a-z0-9._-]{1,100}$'),
  removed          boolean     NOT NULL,
  seq              bigint      CHECK (seq > 0),
  written_at       timestamptz NOT NULL,
  source           text        NOT NULL CHECK (source IN ('delivery', 'import', 'read')),
  CHECK ((source = 'delivery') = (seq IS NOT NULL)),
  PRIMARY KEY (installation_id, repository_id)
);
-- the repositories an installation holds now (the comparison's read and the read's seed)
CREATE INDEX gh_installation_repo_held ON hub.gh_installation_repo (installation_id, repository_id) WHERE NOT removed;

CREATE TABLE hub.gh_installation_position (
  id        smallint    PRIMARY KEY CHECK (id = 1),
  seq       bigint      NOT NULL CHECK (seq >= 0),
  moved_at  timestamptz
);
INSERT INTO hub.gh_installation_position (id, seq) VALUES (1, 0);

CREATE INDEX github_delivery_raw_installations ON hub.github_delivery_raw (seq)
  WHERE event IN ('installation', 'installation_repositories', 'installation_target', 'repository');

REVOKE ALL ON hub.gh_owner, hub.gh_installation, hub.gh_installation_repo, hub.gh_installation_position FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.gh_owner, hub.gh_installation, hub.gh_installation_repo,
  hub.gh_installation_position TO {writer};
