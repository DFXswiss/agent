-- 20261231104300_pull_course: The course of the open pull requests over time, counted anew for the repositories the page counts now
-- requires: 20261231092500_pull_person_figures
-- requires: 20261230120622_covered_pulls
--
-- The chart of the page Pull Requests shows how many pull requests were open at each time (ADR-1516 section 17). Its
-- former points (`core_pull_open_snapshot` and what follows from it) each counted the repositories of their own moment,
-- so the line jumped where repositories began to count. The tables below hold when each pull request was open, so the
-- hub counts the whole past again for exactly the repositories, persons and ages of the page's present total.
--
-- `pull_life`: when a pull request of a counted repository was open: `opened` its creation and each reopening, `closed`
-- the end of each of these times, one fewer while it is open; `ended_at` the last end, null while it is open. `task_id`
-- is its responsible task as far as GitHub's title and the platform's records name one; where the hub keeps the pull
-- request itself (`core_pull`, `covered_pull`) its responsible task there decides. `repo_id` is a row of `core_repo` or
-- of `covered_repo`.
--
-- `pull_life_repo`: per repository when GitHub last answered all of its pull requests changed within the chart's longest
-- window (`read_at`, null while its past is not known), when that is read again (`due_at`), when the repository last
-- counted (`counted_at`), GitHub's ID of the repository that read answered for (`github_id`: another one under the same
-- name starts the past anew), why the newest read failed and since when each one does (`failure`, `failed_at`), and
-- since when the budget of requests to GitHub holds the read that is due (`held_since`, null while it does not).
--
-- `pull_course`: per organization the counted course: `repos` a value made of the IDs of the repositories it counts,
-- `wgs` the workgroups of the responsible tasks in it, `reaches` the sets of them its members read
-- (`core_pull_person_figure.reach`), `ends_at` the newest slot, `ready` whether the past of every repository is known,
-- `reads` a value made of the newest read of each repository, so a finished read is counted whenever it asked.
--
-- `pull_course_line`: the line of one filter: `reach`, `who` and `age` as in `core_pull_person_figure`, everybody's under
-- the reach of no workgroup; `points` the open pull requests at the start of each of the 1,440 slots of 30 minutes up to
-- `pull_course.ends_at`. A line that is 0 throughout has no row.
--
-- The hub deletes the lines of a reach, a person or a filter nothing counts for any more, and the times of a repository
-- whose name another one took.
--
-- Back-fill: none here. The jobs `pulls.lives` and `pulls.course` fill the tables after the start, from GitHub within the
-- budget of its installations; until then the chart says that its past is being worked out. The previous hub code runs
-- on this schema unchanged and neither reads nor writes the tables.
--
-- IDs, numbers, times, counts and fixed words only: no title, name, login or text.

CREATE TABLE hub.pull_life (
  repo_id    uuid          NOT NULL,
  number     integer       NOT NULL CHECK (number > 0),
  org_id     uuid          NOT NULL,
  created_at timestamptz   NOT NULL,
  opened     timestamptz[] NOT NULL,
  closed     timestamptz[] NOT NULL,
  ended_at   timestamptz,
  task_id    uuid,
  stored_at  timestamptz   NOT NULL,
  PRIMARY KEY (repo_id, number),
  CHECK (cardinality(opened) >= 1 AND cardinality(opened) - cardinality(closed) = (ended_at IS NULL)::integer)
);
CREATE INDEX pull_life_ended ON hub.pull_life (repo_id, ended_at);

CREATE TABLE hub.pull_life_repo (
  repo_id    uuid        PRIMARY KEY,
  org_id     uuid        NOT NULL,
  read_at    timestamptz,
  due_at     timestamptz NOT NULL,
  counted_at timestamptz NOT NULL,
  failure    text        CHECK (failure ~ '^[a-z_]{1,32}$'),
  failed_at  timestamptz,
  github_id  bigint,
  held_since timestamptz,
  CHECK ((failure IS NULL) = (failed_at IS NULL))
);

CREATE TABLE hub.pull_course (
  org_id   uuid        PRIMARY KEY,
  repos    uuid        NOT NULL,
  wgs      uuid[]      NOT NULL,
  reaches  uuid[]      NOT NULL,
  ends_at  timestamptz NOT NULL,
  ready    boolean     NOT NULL,
  built_at timestamptz NOT NULL,
  reads    uuid        NOT NULL
);

CREATE TABLE hub.pull_course_line (
  id        bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id    uuid        NOT NULL,
  reach     uuid        NOT NULL,
  who       text        NOT NULL,
  age       text        NOT NULL CHECK (age IN ('all', '24h', '3d', '7d')),
  points    integer[]   NOT NULL CHECK (cardinality(points) = 1440),
  stored_at timestamptz NOT NULL,
  CONSTRAINT pull_course_line_once UNIQUE (org_id, reach, who, age)
);

REVOKE ALL ON hub.pull_life, hub.pull_life_repo, hub.pull_course, hub.pull_course_line FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.pull_life, hub.pull_life_repo, hub.pull_course, hub.pull_course_line TO {writer};
GRANT DELETE ON hub.pull_life, hub.pull_course_line TO {writer};
