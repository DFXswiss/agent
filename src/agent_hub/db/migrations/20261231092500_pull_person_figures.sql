-- 20261231092500_pull_person_figures: the figures of the page Pull Requests per responsible person over every workgroup a reader reads
-- requires: 20261229140500_pull_figures
--
-- The page Pull Requests shows one bar per responsible person, and the bars add up to its total (ADR-1516 section 16).
-- `core_pull_figure` holds a person's figures within one workgroup only, and no request adds figures up (KONZEPT E-101).
-- So the job `coordinator.next_steps` (`agent_hub.pulls.persons`) stores them here over several workgroups.
--
-- `core_pull_person_figure`: figures over the counted rows of `core_pull_shown` and `covered_pull_shown`.
-- `reach`: which workgroups they may name a person of: a value made of the IDs of the workgroups a member reads, of
-- those with an open pull request, so members who read the same ones share one set of figures and no member gets a figure
-- of a workgroup they do not read.
-- `who`: a person's ID, `none` (without a responsible task), `hidden` (the responsible task lies in a workgroup outside
-- the reach) or empty: everybody. Every pull request is counted for exactly one of the first three.
-- `age`, `kind`, `name`, `key`: as in `core_pull_figure`. With `who` empty `name` is `person` (`key` is then one of the
-- three above: a bar) or `known`: 1 while the reach is counted, so a figure without a row is a real 0 only then.
-- A figure that fell to nothing, and every figure of a reach no member has any more, is removed: the table holds the
-- present figures alone, so the job never reads the ones of an access or of a set of workgroups from before.
--
-- Back-fill: none. The first pass of the job fills the table within seconds after the start; until then the reads name
-- no person's figure. The previous hub code runs on this schema unchanged and neither reads nor writes the table.
--
-- IDs, times, counts and fixed words only.

CREATE TABLE hub.core_pull_person_figure (
  id        bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id    uuid        NOT NULL,
  reach     uuid        NOT NULL,
  who       text        NOT NULL,
  age       text        NOT NULL CHECK (age IN ('all', '24h', '3d', '7d')),
  kind      text        NOT NULL CHECK (kind IN ('all', 'feature', 'release')),
  name      text        NOT NULL CHECK (name IN ('open', 'state', 'next', 'repo', 'no_task', 'person', 'known')),
  key       text        NOT NULL,
  value     integer     NOT NULL CHECK (value > 0),
  stored_at timestamptz NOT NULL,
  CHECK ((who = '') = (name IN ('person', 'known'))),
  CONSTRAINT core_pull_person_figure_once UNIQUE (org_id, reach, who, age, kind, name, key)
);

REVOKE ALL ON hub.core_pull_person_figure FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.core_pull_person_figure TO {writer};
