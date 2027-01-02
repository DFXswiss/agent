-- 20270101213700_repo_former_name: the former names of a repository that GitHub renamed, by GitHub's ID of it (ADR-1137)
-- requires: 20261230120622_covered_pulls
--
-- GitHub keeps the ID of a repository when it is renamed. One row per organization, former name, ID and time the
-- repository had the name, written by `agent_hub.pulls.renames` with the stored names it moves to the present one.
-- `present_name`: the name the repository has now, moved on in every row of the ID by a later rename. `held_from`:
-- since when the repository had the name, which is when the hub learned that the one before it no longer had it; the
-- epoch where the hub knows none before it. So a repository that had a name twice, with another one between, has two
-- rows. `renamed_at`: when the hub learned that it left the name, the last time while nobody else had it;
-- `first_renamed_at`: the first time it ever left the name, which says who had the name first. `taken_at`: since when
-- another repository has the former name; from then on that name means the other repository alone. `source`: what told
-- the hub: GitHub's delivery (`event`), the comparison with the list of the installations (`comparison`) or the
-- versioned list of the core repositories (`list`).
--
-- The hub deletes no row (E-66) and `hub.keep_row()` keeps every overwritten one. The table starts empty: the
-- comparison fills it with the renames of before. The previous hub code runs on this schema unchanged.

CREATE TABLE hub.repo_former_name (
  org_id       uuid        NOT NULL,
  full_name    text        NOT NULL
               CHECK (full_name = lower(full_name) AND full_name ~ '^[a-z0-9][a-z0-9-]{0,38}/[a-z0-9._-]{1,100}$'),
  github_id    bigint      NOT NULL CHECK (github_id > 0),
  held_from    timestamptz NOT NULL DEFAULT 'epoch',
  present_name text        NOT NULL
               CHECK (present_name = lower(present_name)
                 AND present_name ~ '^[a-z0-9][a-z0-9-]{0,38}/[a-z0-9._-]{1,100}$'),
  renamed_at   timestamptz NOT NULL,
  first_renamed_at timestamptz NOT NULL,
  taken_at     timestamptz,
  source       text        NOT NULL CHECK (source IN ('event', 'comparison', 'list')),
  PRIMARY KEY (org_id, full_name, github_id, held_from)
);

REVOKE ALL ON hub.repo_former_name FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.repo_former_name TO {writer};

CREATE TRIGGER repo_former_name_history AFTER UPDATE OR DELETE ON hub.repo_former_name
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'org_id,full_name,github_id,held_from', '', '', '');
