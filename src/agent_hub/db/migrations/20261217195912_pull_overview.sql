-- 20261217195912_pull_overview: The organization's setting of the open pull request overview and the repositories the hub reads only for it (ADR-1516)
-- requires: 20261215213012_core_pull_facts
--
-- `hub.core_pull_overview` is an organization's setting of the open pull request overview (ADR-1516 section 1): the
-- ordered list of its repositories (`owner/name` as the admin wrote it). No row exists by default and no migration
-- writes one: an organization without a row shows no repository. An admin's change overwrites the row, and the
-- trigger keeps the old one in `hub.row_history` (rule E-66). The hub deletes no row.
--
-- `hub.core_repo.coordinated` tells a repository of the core list (`core_repos.json`, ADR-1137 section 1) from one the
-- hub reads only because the overview setting of the core organization names it (ADR-1516 section 2): only a
-- coordinated repository takes part in the coordination of A38 (task links, merge obligations, stages, the device's
-- list of core repositories, the repository overview of ADR-1137). Every existing row is a core repository. Additive:
-- the previous hub code neither writes nor reads the column, and a row it inserts is coordinated.

CREATE TABLE hub.core_pull_overview (
  org_id  uuid        PRIMARY KEY,
  repos   text[]      NOT NULL CHECK (cardinality(repos) <= 50),
  set_by  uuid        NOT NULL,
  set_at  timestamptz NOT NULL
);

CREATE TRIGGER core_pull_overview_history AFTER UPDATE OR DELETE ON hub.core_pull_overview
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'org_id', '', '', '');

ALTER TABLE hub.core_repo ADD COLUMN coordinated boolean NOT NULL DEFAULT true;

REVOKE ALL ON hub.core_pull_overview FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.core_pull_overview TO {writer};
