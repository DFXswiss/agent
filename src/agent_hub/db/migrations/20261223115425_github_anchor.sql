-- 20261223115425_github_anchor: the anchor reconciliation of the pull reader compares the mirror (ADR-2032 S7, slice one)
-- requires: 20261222201947_github_mirror
-- requires: 20261214110324_core_pulls
--
-- Work package S7 of ADR-2032 turns the pull reader's reconciliation into the anchor of plan section 5.4. Its first
-- slice compares before anything switches: while the switches `github_mirror_reader` and `github_mirror` of
-- `src/agent_hub/features.json` are both on, every page of the reconciliation that GitHub answered is compared with
-- the mirror's rows of the same pull requests (`agent_hub.ghmirror.anchor`), with no request of its own. Nothing reads
-- these tables to decide anything; the reader reads and writes `hub.core_*` as before.
--
-- `gh_anchor`: the anchor's current result per pull request of a listed repository (`repo_id` the row of
-- `hub.core_repo`, `number` the pull request's number), written only when its result changes: the cause (`equal` or a
-- difference), the fields that differ, since when it differs (`since`; for `equal` since when it agrees) and whether the
-- difference was counted (`counted`). A difference counts only once it has lasted the settling time
-- (`anchor.SETTLE_SECONDS`), so a delivery that arrives seconds after the anchor's read counts no difference but one
-- `delivery_late`. The partial index names the pull requests of a repository whose last result was a difference, so
-- the last page of a reconciliation compares them again also when GitHub no longer lists them.
--
-- `gh_anchor_count`: per UTC day and cause how many differences were counted, and `compared` the pull requests the
-- anchor compared that day; an update only adds. A clean day is a day with `compared` above 0 and no
-- `delivery_missing`, `projection` or `unexplained` (`anchor.DEFECTS`).
--
-- `gh_pull_open`: the mirror's open pull requests of a repository, which the last page of a reconciliation compares
-- with GitHub's list, read by this partial index instead of every pull request the repository ever had.
--
-- The hub's previous code never reads these tables; this migration changes no existing table and adds one index to
-- `hub.gh_pull`.

CREATE TABLE hub.gh_anchor (
  repo_id     uuid        NOT NULL,
  number      integer     NOT NULL CHECK (number > 0),
  cause       text        NOT NULL CHECK (cause IN ('equal', 'repository_unknown', 'not_projected', 'tie',
                                                    'delivery_missing', 'projection', 'unexplained')),
  fields      text[]      NOT NULL,
  since       timestamptz NOT NULL,
  counted     boolean     NOT NULL,
  changed_at  timestamptz NOT NULL,
  PRIMARY KEY (repo_id, number),
  CHECK (cause <> 'equal' OR (NOT counted AND cardinality(fields) = 0))
);
CREATE INDEX gh_anchor_differs ON hub.gh_anchor (repo_id) INCLUDE (number) WHERE cause <> 'equal';

CREATE TABLE hub.gh_anchor_count (
  day    date   NOT NULL,
  cause  text   NOT NULL CHECK (cause IN ('compared', 'delivery_late', 'repository_unknown', 'not_projected', 'tie',
                                          'delivery_missing', 'projection', 'unexplained')),
  count  bigint NOT NULL CHECK (count > 0),
  PRIMARY KEY (day, cause)
);

CREATE INDEX gh_pull_open ON hub.gh_pull (repository_id) INCLUDE (number) WHERE state = 'open';

REVOKE ALL ON hub.gh_anchor, hub.gh_anchor_count FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.gh_anchor, hub.gh_anchor_count TO {writer};
