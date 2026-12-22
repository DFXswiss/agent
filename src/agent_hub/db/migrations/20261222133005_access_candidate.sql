-- 20261222133005_access_candidate: the prepared candidate lists of the access decision (ADR-1963)
--
-- The access decision (`agent_hub.models.access`) judged every further subscription an organization may use in the
-- request: the release rule, the record's verdict with its signature check and the verification of the membership
-- logs of the record's owner. At 1,000 released subscriptions that crossed 100 ms (ADR-1191, inventory V7 and V33).
-- These two tables hold what it computed per organization and release that no session changes, built outside the
-- request where it can (`agent_hub.models.candidate_rows`); the decision reads them in one statement, checks in the
-- same statement that every row was built from the current data and judges a row that was not through the current
-- path, so it never trusts a stale row.
--
-- `access_candidate`: one row per organization, mode and released further subscription. `platform`: built for a
-- decision with the verified platform state (a platform device's, or the outage check of an organization) or without
-- it - the release rule and the verdict depend on it. `named` and `pooled`: how the release reaches the organization
-- (`agent_hub.subscriptions.shared.Release`). `record_version`, `record_updated_at` and `use_set_at`: the versions of
-- the record and of its use the row was built from. `verdict`, `author_key` (empty without one) and `mac`: the record's
-- verdict under a MAC with a key only the hub process holds (`key_id`), over the digest of the record's exact stored
-- bytes, the author's key, the owner's epochs and the basis of the author's key (ADR-1963 section 3).
--
-- `access_candidate_list`: one row per organization and mode with the versions of its release set: the
-- organization's log head, the platform log's head, and the number and newest `set_at` of the uses that name the
-- organization or the operator's pool; a release missing from `access_candidate` is seen by them. `releases`: the
-- number of rows the set had when the list was written, so a row removed behind the hub's back is seen as well;
-- `mac` and `key_id`: the list's MAC under the hub's key over the organization, the mode, the versions and that
-- number, so a database writer cannot change the list unseen. It is written only when every release of the set has
-- a row that holds.
--
-- Derived rows only, holding nothing the hub received: a rebuild overwrites a row and removes the row of a release
-- that no longer exists (owner's decision of 2026-12-22, `agent_hub.storage.history.EXEMPT`); the backup leaves both
-- tables out and a restored hub rebuilds them by the job `access.candidate_rows`. Additive: the previous hub code starts
-- on this schema and ignores the tables.

CREATE TABLE hub.access_candidate (
  org_id            uuid        NOT NULL,
  platform          boolean     NOT NULL,
  credential_id     uuid        NOT NULL,
  owner_id          uuid        NOT NULL,
  named             boolean     NOT NULL,
  pooled            boolean     NOT NULL,
  record_version    bigint      NOT NULL,
  record_updated_at timestamptz NOT NULL,
  use_set_at        timestamptz NOT NULL,
  verdict           text        NOT NULL CHECK (verdict IN ('verified', 'unverifiable')),
  author_key        bytea       NOT NULL CHECK (octet_length(author_key) <= 64),
  mac               bytea       NOT NULL CHECK (octet_length(mac) = 32),
  key_id            text        NOT NULL CHECK (key_id ~ '^[a-z0-9-]{{1,64}}$'),
  built_at          timestamptz NOT NULL,
  PRIMARY KEY (org_id, platform, credential_id),
  CHECK (named OR pooled)
);
-- the rows of one record, rebuilt in the transaction of its write (`candidate_rows.rebuild_record`)
CREATE INDEX access_candidate_credential ON hub.access_candidate (credential_id);

CREATE TABLE hub.access_candidate_list (
  org_id       uuid        NOT NULL,
  platform     boolean     NOT NULL,
  log_seq      integer     CHECK (log_seq >= 0),
  platform_seq integer     CHECK (platform_seq >= 0),
  uses         integer     NOT NULL CHECK (uses >= 0),
  uses_set_at  timestamptz,
  releases     integer     NOT NULL CHECK (releases >= 0),
  mac          bytea       NOT NULL CHECK (octet_length(mac) = 32),
  key_id       text        NOT NULL CHECK (key_id ~ '^[a-z0-9-]{{1,64}}$'),
  built_at     timestamptz NOT NULL,
  PRIMARY KEY (org_id, platform)
);

REVOKE ALL ON hub.access_candidate FROM PUBLIC;
REVOKE ALL ON hub.access_candidate_list FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.access_candidate TO {writer};
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.access_candidate_list TO {writer};
